"""`scripts/ondo.py` against a fake Ondo Perps: the login, quotes, orders and withdrawals."""
import contextlib
import datetime
import importlib.util
import io
import json
import re
import os
import shutil
import subprocess
import sys
import pathlib
import tempfile
import time
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "ondo.py"
DEV_SIGNER = pathlib.Path(__file__).resolve().parent / "dev-signer.mjs"
OWNER_KEY = 0xA11CE
OTHER_KEY = 0xB0B
OTHER = "0x" + "22" * 20


def load():
    mod = types.ModuleType("ondo")
    mod.__dict__["__name__"] = "ondo"
    mod.__dict__["__file__"] = str(SCRIPT)
    exec(compile(SCRIPT.read_text(), str(SCRIPT), "exec"), mod.__dict__)
    return mod


_spec = importlib.util.spec_from_file_location("local_vault", pathlib.Path(__file__).resolve().parent / "local_vault.py")
dev = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dev)
OWNER = dev.address_of(OWNER_KEY)

PAIR = {"market": "NVDA-USD.P", "longName": "NVIDIA", "pair": {"base": "NVDA", "quote": "USD"},
        "baseIncrement": "0.01", "quoteIncrement": "0.01", "makerFee": "0.0002", "takerFee": "0.0005",
        "marginInfo": [{"positionBracketUsd": "1000000", "maxLeverage": "15", "maintenanceMarginRate": "0.03334",
                        "maintenanceAmount": "0"}],
        "defaultLeverage": "15", "maxPositionBaseSize": "5000", "tags": ["Stock"], "tradingState": "TRADING"}


class FakeOndo:
    """Answers the helper's requests from a small in-memory exchange and records every call."""

    def __init__(self, mod):
        self.mod = mod
        self.calls = []
        self.auth = []
        self.grants_api_keys = True
        self.key_scopes = {}
        self.key_names = {}
        self.session_challenged_on_provision = True
        self.deleted_keys = []
        self.made_keys = 0
        self.terms = 0
        self.balance = {"marginBalance": "1000", "walletBalance": "1000", "availableMargin": "1000",
                        "withdrawableMargin": "1000", "usedMargin": "0", "unrealizedPnl": "0", "marginRatio": "0"}
        self.positions = []
        self.orders = {}
        self.leverage = "15"
        self.address_book = []
        self.challenge_host = mod.APP_HOST
        self.challenge_address = None
        self.challenge_expiration = None
        self.book_challenge = None
        self.reduce_only_refuses_ioc = False
        self.signer = None
        self.withdrawals = {}
        self.withdrawal_rows = []
        self.twaps = []
        self.stop_bodies = []
        self.twap_stopped = False
        self.deposit_addresses = []
        self.fills = []
        self.points = {}
        self.point_seasons = 2

    def place(self, body):
        resting = body.get("timeInForce") == "GTC"
        placed = {"orderId": f"o{len(self.orders) + 1}", "clientOrderId": body["clientOrderId"], "market": body["market"],
                  "side": body["side"], "type": body["type"], "price": body.get("price", "0"), "size": body["size"],
                  "filledSize": "0" if resting else body["size"],
                  "filledCost": "0" if resting else str(float(body["size"]) * 100), "fee": "0.1",
                  "status": "open" if resting else "fullyfilled", "reduceOnly": bool(body.get("reduceOnly"))}
        self.orders[body["clientOrderId"]] = placed
        return placed

    def stop_twap(self, method):
        self.twap_stopped = self.twap_stopped or method == "DELETE"
        return self.twap_stopped

    def posts(self, path):
        return [c for c in self.calls if c[0] == "POST" and c[1] == path]

    SESSION_PATHS = ("/v1/auth/erc-4361/address_book/", "/v1/api_keys")
    TRANSFER_PATHS = ("/v1/withdraw", "/v1/provision_address", "/v1/wallet/deposit_address/list",
                      "/v1/wallet/address_book", "/v1/auth/erc-4361/address_book/", "/v1/get_withdrawal_status")

    def __call__(self, method, path, body=None, token=None, api_key=None, timeout=20):
        self.calls.append((method, path, body))
        self.auth.append("session" if token else "api-key" if api_key else None)
        self.both = getattr(self, "both", []) + ([path] if token and api_key else [])
        mod = self.mod
        # As Ondo answers (live, 2026-12-01): a key alone is refused there; with a session it authenticates by the session.
        if api_key and not token and path.startswith(self.SESSION_PATHS):
            raise mod.ApiError("key_not_allowed_for_action", "api keys cannot be used with this end-point", 403)
        if api_key and path.startswith(self.TRANSFER_PATHS) and "transfer" not in self.key_scopes.get(api_key["keyId"], []):
            raise mod.ApiError("key_doesnt_have_scope", "no transfer scope", 403)
        if method == "DELETE" and path.startswith("/v1/api_keys/"):
            key_id = path.rsplit("/", 1)[1]
            self.deleted_keys.append(key_id)
            self.key_scopes.pop(key_id, None)
            return None
        if method == "GET" and path == "/v1/api_keys":
            return [{"keyId": k, "name": self.key_names.get(k, "Butler"), "scopes": v} for k, v in self.key_scopes.items()]
        if api_key and api_key["keyId"] not in self.key_scopes:
            raise mod.ApiError("api_key_not_found", "no such key", 401)
        if api_key and path == "/v1/provision_address" and self.session_challenged_on_provision is None:
            pass
        if token and path == "/v1/provision_address" and self.session_challenged_on_provision:
            raise mod.Refused("Ondo Perps answered 403 with something that is not JSON; nothing is known from it")
        if path == "/v1/markets":
            return {"perps": {"tradingPairs": [PAIR]},
                    "tokenConfig": [{"id": "USDC", "networks": {"arbitrum": {}, "ethereum": {}}}]}
        if path == "/v1/perps/contracts":
            return [{"market": "NVDA-USD.P", "disabled": False, "isClosed": False, "lastPrice": "100",
                     "nextFundingRate": "0.0000125", "priceChangePercent": "1"}]
        if path.startswith("/v1/perps/funding_rate_history"):
            return self.funding_rows[:int(path.rsplit("limit=", 1)[1])]
        if path.startswith("/v1/perps/depth"):
            return {"asks": [["100.00", "5"], ["100.20", "5"], ["103.00", "50"]],
                    "bids": [["99.90", "5"], ["99.70", "5"], ["97.00", "50"]]}
        if path == "/v1/auth/erc-4361/login/get_challenge":
            address = self.challenge_address or body["walletAddress"]
            self.message = (f"{self.challenge_host} wants you to sign in with your Ethereum account:\n{address}\n\n"
                            f"Access your Ondo Perps trading account.\n\nURI: https://{self.challenge_host}\n"
                            "Version: 1\nChain ID: 1\nNonce: abc\nIssued At: 2026-11-19T10:20:39Z"
                            + (f"\nExpiration Time: {self.challenge_expiration}" if self.challenge_expiration else ""))
            return {"id": "ch1", "message": self.message}
        if path == "/v1/auth/erc-4361/login/complete_challenge":
            self.signer = mod.recover(mod.personal_digest(self.message), body["signature"])
            return {"token": "jwt", "expirationSecs": int(time.time()) + 86400, "accountId": "42", "newAccount": True}
        if path == "/v1/api_keys":
            if not self.grants_api_keys:
                raise mod.ApiError("forbidden", "not enabled", 403)
            self.made_keys += 1
            key_id = f"ondoKeyId_{self.made_keys}"
            self.key_scopes[key_id] = body["scopes"]
            return {"keyId": key_id, "secretKey": f"ondoApiSecret_{self.made_keys}", "scopes": body["scopes"]}
        if path == "/v1/agreement":
            self.terms = body["termsVersion"]
            return None
        if path == "/v1/account":
            return {"accountID": "42", "accountState": "open", "termsVersion": self.terms, "withdrawalFeeUSD": "1",
                    "disabledFunctionality": {}, "cooldownPeriodSecs": 0}
        if path.startswith("/v1/perps/fills"):
            return self.fills
        if path.startswith("/v1/points/rank?season="):
            season = int(path.rsplit("=", 1)[1])
            if not 1 <= season <= self.point_seasons:
                raise mod.ApiError("bad_query_param", f"season must be 1 or {self.point_seasons}", 400)
            return self.points.get(season, {
                "rank": -1, "username": "example-board-name-0001", "updatedUnix": 1797382861, "totalPoints": 0,
                "tradingPoints": 0, "alphaStratPoints": 0, "marketBoostPoints": 0, "bonusPoints": 0, "referralPoints": 0})
        if path == "/v1/perps/balance":
            return self.balance
        if path == "/v1/perps/positions":
            full = {"averageEntryPrice": "100", "markPrice": "100", "notionalValue": "0", "usedMargin": "0",
                    "leverage": "5", "unrealizedPnl": "0", "liquidationPrice": "80"}
            return [{**full, **p} for p in self.positions]
        if path.startswith("/v1/perps/leverage") and method == "GET":
            return [{"market": "NVDA-USD.P", "leverage": self.leverage}]
        if path == "/v1/perps/leverage":
            self.leverage = body["leverage"]
            return None
        if path.startswith("/v1/perps/orders?"):
            status = path.split("status=")[1].split("&")[0]
            return [o for o in self.orders.values() if o["status"] == status]
        if method == "DELETE" and path.startswith("/v1/perps/stop_order?market="):
            return None
        if path == "/v1/perps/stop_order":
            self.stop_bodies.append(body)
            return {"market": body["market"], "stopLoss": body["triggerPrice"], "takeProfit": None}
        if path.startswith("/v1/perps/orders/o"):
            found = next((o for o in self.orders.values() if o["orderId"] == path.rsplit("/", 1)[1]), None)
            if not found:
                raise mod.ApiError("order_not_found", "no such order", 400)
            if method == "DELETE":
                found["status"] = "canceled"
            return found
        if path.startswith("/v1/perps/orders/client:"):
            found = self.orders.get(path.rsplit(":", 1)[1])
            if not found:
                raise mod.ApiError("order_not_found", "no such order", 400)
            return found
        if path == "/v1/perps/orders" and method == "POST":
            if self.reduce_only_refuses_ioc and body.get("timeInForce") == "IOC" and body.get("reduceOnly"):
                raise mod.ApiError("reduce_only_invalid_tif", "no", 400)
            return self.place(body)
        if path == "/v1/perps/orders/batch" and method == "POST":
            return {"addedOrders": [self.place(b) for b in body["orders"]], "failedOrders": []}
        if path.startswith("/v1/perps/orders/batch?") and method == "DELETE":
            ids = mod.urllib.parse.unquote(path.split("orderIDs=")[1]).split(",")
            done = []
            for o in self.orders.values():
                if o["orderId"] in ids:
                    o["status"] = "canceled"
                    done.append(o)
            return {"successfulCancels": done, "failedCancels": []}
        if path == "/v1/perps/twap/order":
            self.twaps.append(body)
            return {"twapId": "twap_1", "market": body["market"], "side": body["side"], "orderStatus": "running",
                    "totalSize": body["size"], "filledSize": "0", "runningTime": body["runningTime"],
                    "frequency": body["frequency"], "reduceOnly": body["reduceOnly"]}
        if path.startswith("/v1/perps/twap/order/twap_1"):
            return {"twapId": "twap_1", "market": "NVDA-USD.P", "side": "buy",
                    "orderStatus": "canceled" if self.stop_twap(method) else "running",
                    "totalSize": "2", "filledSize": "0.5"}
        if path == "/v1/wallet/address_book":
            return {"addressBook": self.address_book}
        if path == "/v1/auth/erc-4361/address_book/get_challenge":
            self.message = self.book_challenge or (
                f"Sign this message to add withdrawal address {body['withdrawalAddress']} to your address book.")
            return {"id": "ch2", "message": self.message}
        if path == "/v1/auth/erc-4361/address_book/complete_challenge":
            self.signer = mod.recover(mod.personal_digest(self.message), body["signature"])
            self.address_book.append({"withdrawalAddress": mod.checksum(OWNER), "label": body["addressLabel"]})
            return None
        if path == "/v1/get_withdrawal_status":
            found = self.withdrawals.get(body["customer_withdrawal_id"])
            if not found:
                raise mod.ApiError("withdrawal_not_found", "none", 400)
            return found
        if path == "/v1/withdraw":
            self.withdrawals[body["customer_withdrawal_id"]] = {"withdrawal_id": "w1", "withdrawal_status": "pending"}
            return {"withdrawal_id": "w1", "withdrawal_status": "pending"}
        if path == "/v1/provision_address":
            address = "0x" + f"{len(self.deposit_addresses) // 3 + 0xa0:02x}" * 20
            for net in ("avalanche", "ethereum", "arbitrum"):
                self.deposit_addresses.append({"coin": "USDC", "network": net, "address": address,
                                               "depositDestination": body["deposit_destination"]})
            return {"address": address, "chain": "avax-c-chain", "accountId": body["deposit_destination"]["id"],
                    "symbol": "USDC"}
        if path == "/v1/wallet/withdrawals":
            return self.withdrawal_rows
        if path == "/v1/wallet/deposit_address/list":
            return [r for r in self.deposit_addresses if r["coin"] in body["coins"]
                    and r["network"] == body.get("network", r["network"])]
        raise AssertionError(f"unexpected request {method} {path}")


def iso(ago_s):
    return datetime.datetime.fromtimestamp(time.time() - ago_s, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class OndoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["ONDO_PERPS_HOME"] = self.tmp.name
        self.ondo = load()
        self.ondo.SCRATCH_DIR = self.tmp.name
        self.ondo.time.sleep = lambda s: None
        self.fake = FakeOndo(self.ondo)
        self.ondo._http = self.fake
        self.vault = dev.LocalVault()
        self.ondo._vault = self.vault
        self.butler = dev.FakeButler(self.ondo, OWNER_KEY)
        self.ondo._butler = self.butler
        self.chain_reads = []
        self.ondo.wallet_usdc = lambda address: self.chain_reads.append(address) or self.ondo.Decimal("5")

    def open_account(self):
        self.butler.approve(self.ondo.login(OWNER, True))
        return self.ondo.login(OWNER, True)

    def signed_in(self):
        self.open_account()
        self.fake.calls.clear()
        self.fake.auth.clear()
        self.butler.calls.clear()

    def in_book(self):
        self.fake.address_book = [{"withdrawalAddress": self.ondo.checksum(OWNER)}]

    def lapse(self):
        self.ondo._save_session(OWNER, expirationSecs=int(time.time()) + 10)

    def run_cli(self, *argv):
        return self.ondo.main([argv[0], "--owner", OWNER, *argv[1:]])

    def sign(self, prepared, key=OWNER_KEY):
        with open(prepared["typedDataFile"]) as f:
            typed = json.load(f)
        account = typed["domain"]["verifyingContract"].lower()
        return dev.sign_digest(key, self.ondo.approval_digest(typed["message"], account))

    def approve(self, prepared, key_name):
        return self.run_cli("confirm", "--key", key_name, "--signature", self.sign(prepared))

    def refused(self, fn, *args):
        with self.assertRaises(self.ondo.Refused) as e:
            fn(*args)
        return str(e.exception)


class CryptoTest(OndoTest):
    def test_known_vectors(self):
        o = self.ondo
        self.assertEqual(o.keccak(b"").hex(), "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470")
        self.assertEqual(dev.address_of(1), "0x7e5f4552091a69125d5dfcb7b8c2659029395bdf")
        self.assertEqual(o.checksum("0x5aaeb6053f3e94c9b9a09f33669435e7ef1beaed"),
                         "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed")
        self.assertEqual(o.personal_digest("hello world").hex(),
                         "d9eba16ed0ecae432b71fe008c98cc872bb4cc214d3220a36f365326cf807d68")

    def test_a_signature_recovers_to_its_key(self):
        o = self.ondo
        digest = o.personal_digest("sign in")
        self.assertEqual(o.recover(digest, dev.sign_digest(0xABC123, digest)), dev.address_of(0xABC123))

    def test_the_python_helper_holds_no_key_and_cannot_sign(self):
        self.assertFalse(hasattr(self.ondo, "sign_digest"))
        self.assertNotIn("privateKey", SCRIPT.read_text())


class LoginTest(OndoTest):
    LOGIN = "/v1/auth/erc-4361/login/"

    def test_nothing_signs_in_before_the_owner_accepts_the_terms(self):
        self.assertEqual(self.ondo.key_status(OWNER)["action"], "open-account")
        self.assertIn("accept", self.refused(self.ondo.login, OWNER, False))
        self.assertEqual((self.fake.calls, self.butler.calls), ([], []))
        self.assertEqual(self.ondo.account(OWNER)["exists"], False)

    def test_the_first_login_is_a_card_the_wallet_signs_and_finishes_when_run_again(self):
        waiting = self.ondo.login(OWNER, True)
        self.assertEqual((waiting["done"], waiting["needsApproval"]), (False, True))
        self.assertTrue(waiting["card"].startswith("acp wallet sign-message --message "))
        self.assertIn(f'--idempotency-key {waiting["key"]}', waiting["card"])
        self.assertIn("accept its terms", waiting["card"])
        self.assertEqual(waiting["check"], f'bevo-read request {waiting["key"]} --route execute')
        self.assertTrue(0 < waiting["approveWithinSeconds"] <= 270)
        with open(waiting["messageFile"]) as f:
            self.assertEqual(f.read(), self.fake.message)
        self.assertEqual(self.fake.posts(self.LOGIN + "complete_challenge"), [])
        again = self.ondo.login(OWNER, True)
        self.assertEqual((again["done"], again["key"]), (False, waiting["key"]))
        self.assertEqual(len(self.fake.posts(self.LOGIN + "get_challenge")), 1)
        self.butler.approve(waiting)
        out = self.ondo.login(OWNER, True)
        self.assertEqual(self.fake.signer, OWNER)
        self.assertEqual((self.fake.terms, out["done"], out["apiKeyScopes"]), (1, True, ["trade", "transfer"]))
        self.assertEqual(self.fake.posts("/v1/api_keys")[0][2]["scopes"], ["trade", "transfer"])
        self.assertEqual(self.ondo.key_status(OWNER)["action"], "ready")
        self.assertFalse(os.path.exists(self.ondo.LOGIN_PENDING_FILE))

    def test_a_card_approved_after_ondos_five_minutes_starts_again(self):
        waiting = self.ondo.login(OWNER, True)
        self.butler.approve(waiting)
        real = self.ondo.time.time
        self.ondo.time.time = lambda: real() + 400
        again = self.ondo.login(OWNER, True)
        self.assertEqual(again["done"], False)
        self.assertNotEqual(again["key"], waiting["key"])
        self.assertEqual(len(self.fake.posts(self.LOGIN + "get_challenge")), 2)

    def test_a_card_signed_after_five_minutes_while_ondos_message_is_still_good_finishes_the_login(self):
        self.fake.challenge_expiration = iso(-330)
        waiting = self.ondo.login(OWNER, True)
        self.butler.approve(waiting)
        real = self.ondo.time.time
        self.ondo.time.time = lambda: real() + 300
        out = self.ondo.login(OWNER, True)
        self.assertEqual(out["done"], True)
        self.assertEqual(self.fake.signer, OWNER)
        self.assertEqual(len(self.fake.posts(self.LOGIN + "get_challenge")), 1)
        self.assertEqual(len(self.fake.posts(self.LOGIN + "complete_challenge")), 1)
        self.assertEqual(list(self.butler.cards), [waiting["key"]])
        self.assertFalse(os.path.exists(self.ondo.LOGIN_PENDING_FILE))

    def test_a_card_signed_after_ondos_message_expired_starts_again(self):
        self.fake.challenge_expiration = iso(-290)
        waiting = self.ondo.login(OWNER, True)
        self.butler.approve(waiting)
        real = self.ondo.time.time
        self.ondo.time.time = lambda: real() + 300
        again = self.ondo.login(OWNER, True)
        self.assertEqual(again["done"], False)
        self.assertNotEqual(again["key"], waiting["key"])
        self.assertEqual(len(self.fake.posts(self.LOGIN + "get_challenge")), 2)
        self.assertEqual(self.fake.posts(self.LOGIN + "complete_challenge"), [])

    def test_a_rejected_card_or_another_wallets_signature_signs_nobody_in(self):
        waiting = self.ondo.login(OWNER, True)
        self.butler.cards[waiting["key"]] = "rejected"
        self.assertIn("was rejected", self.refused(self.ondo.login, OWNER, True))
        self.assertFalse(os.path.exists(self.ondo.LOGIN_PENDING_FILE))
        waiting = self.ondo.login(OWNER, True)
        self.butler.approve(waiting, OTHER_KEY)
        self.assertIn("not this wallet's", self.refused(self.ondo.login, OWNER, True))
        self.assertEqual(self.fake.posts(self.LOGIN + "complete_challenge"), [])

    def test_a_challenge_from_another_site_or_for_another_address_is_never_put_on_a_card(self):
        self.fake.challenge_host = "evil.example"
        self.assertIn("nothing was signed", self.refused(self.ondo.login, OWNER, True))
        self.fake.challenge_host = self.ondo.APP_HOST
        self.fake.challenge_address = OTHER
        self.assertIn("nothing was signed", self.refused(self.ondo.login, OWNER, True))
        self.assertFalse(os.path.exists(self.ondo.LOGIN_PENDING_FILE))

    def test_the_session_is_one_wallets_in_the_vault_and_never_on_disk(self):
        self.signed_in()
        self.assertEqual(self.ondo.key_status(OTHER)["action"], "open-account")
        self.assertIn("no Ondo account", self.refused(self.ondo.withdraw, OTHER, "50", None, "k2:withdraw"))
        self.assertEqual(self.vault.items[OWNER]["session"]["apiKey"]["secret"], "ondoApiSecret_1")
        for path in pathlib.Path(self.tmp.name).rglob("*"):
            if path.is_file():
                self.assertNotIn("ondoApiSecret_1", path.read_text())
                self.assertNotIn('"token"', path.read_text())

    def test_the_vault_is_read_once_in_a_run(self):
        self.signed_in()
        self.vault.reads = 0
        self.ondo._SESSIONS.clear()
        self.ondo.account(OWNER)
        self.assertEqual(self.vault.reads, 1)

    def test_after_the_session_runs_out_the_key_reads_funds_and_withdraws_with_no_new_sign_in(self):
        self.signed_in()
        self.in_book()
        self.lapse()
        self.assertEqual(self.ondo.key_status(OWNER)["apiKey"], "ready")
        self.assertEqual(self.ondo.account(OWNER)["exists"], True)
        self.assertTrue(self.ondo.deposit_plan(OWNER, "10")["depositAddress"].startswith("0x"))
        out = self.ondo.withdraw(OWNER, "50", None, "k:withdraw")
        self.assertEqual(out["status"], "pending")
        self.assertEqual(set(self.fake.auth) - {None}, {"api-key"})
        self.assertEqual(self.butler.calls, [])
        self.assertEqual(self.fake.posts("/v1/withdraw")[0][2]["address"], self.ondo.checksum(OWNER))

    def test_the_first_withdrawal_address_needs_the_session_before_any_card(self):
        # Ondo takes no API key on its address book: only a signed-in session adds to it.
        self.signed_in()
        self.lapse()
        self.assertIn("run `login`", self.refused(self.ondo.withdraw, OWNER, "50", None, "k:withdraw", False))
        self.assertEqual((self.butler.calls, self.fake.posts("/v1/withdraw")), ([], []))
        self.butler.approve(self.ondo.login(OWNER, False))
        self.ondo.login(OWNER, False)
        waiting = self.ondo.withdraw(OWNER, "50", None, "k:withdraw")
        self.assertEqual((waiting["done"], waiting["needsApproval"]), (False, True))
        self.butler.approve(waiting)
        self.assertEqual(self.ondo.withdraw(OWNER, "50", None, "k:withdraw")["status"], "pending")
        self.assertEqual(self.fake.signer, OWNER)
        book = [a for c, a in zip(self.fake.calls, self.fake.auth) if "address_book/" in c[1]]
        self.assertEqual(book, ["session", "session"])

    def old_trade_only_key(self):
        self.signed_in()
        self.fake.key_scopes["ondoKeyId_old"] = ["trade"]
        self.ondo._save_session(OWNER, apiKey={"keyId": "ondoKeyId_old", "secret": "s"})
        self.lapse()

    def test_everything_is_done_on_the_key_even_while_the_session_lasts(self):
        self.signed_in()
        self.in_book()
        self.ondo.account(OWNER)
        self.ondo.main(["open", "--owner", OWNER, "--market", "NVDA", "--side", "long", "--size", "5",
                        "--leverage", "5", "--worst-price", "100.5", "--key", "k:open"])
        self.ondo.deposit_plan(OWNER, "10")
        self.ondo.withdraw(OWNER, "50", None, "k:withdraw")
        self.assertEqual(set(self.fake.auth) - {None}, {"api-key"})

    def test_a_trade_only_key_from_before_does_nothing_until_a_sign_in_makes_the_new_key(self):
        self.old_trade_only_key()
        self.assertEqual(self.ondo.key_status(OWNER)["action"], "login")
        unread = self.ondo.account(OWNER)
        self.assertEqual((unread["unreadable"], unread["needsApproval"]), (True, True))
        self.assertEqual(set(self.fake.auth) - {None}, set())
        self.assertIn("run `login`", self.refused(self.ondo.withdraw, OWNER, "50", None, "k:withdraw"))
        self.assertIn("run `login`", self.refused(self.run_cli, "withdraw", "--amount", "50", "--key", "k:withdraw"))
        self.assertEqual(self.fake.posts("/v1/withdraw"), [])

    def test_the_next_sign_in_replaces_a_trade_only_key_and_deletes_it_at_ondo(self):
        self.old_trade_only_key()
        self.butler.approve(self.ondo.login(OWNER, False))
        out = self.ondo.login(OWNER, False)
        self.assertEqual(out["apiKeyScopes"], ["trade", "transfer"])
        # The key the vault forgot (ondoKeyId_1) goes too: one key per account.
        self.assertEqual(sorted(self.fake.deleted_keys), ["ondoKeyId_1", "ondoKeyId_old"])
        key = self.vault.items[OWNER]["session"]["apiKey"]
        self.assertEqual((key["keyId"], key["scopes"]), ("ondoKeyId_2", ["trade", "transfer"]))
        self.assertEqual(self.ondo.login(OWNER, False).get("apiKeyScopes"), None)

    def test_a_deposit_address_is_made_on_the_key_never_the_session(self):
        # From Butler's servers Ondo's edge challenges provision_address under the session.
        self.signed_in()
        self.assertTrue(self.ondo.deposit_plan(OWNER, "10")["depositAddress"].startswith("0x"))
        made = [a for c, a in zip(self.fake.calls, self.fake.auth) if c[1] == "/v1/provision_address"]
        self.assertEqual(made, ["api-key"])

    def test_a_deposit_on_a_trade_only_key_makes_the_new_key_under_the_live_session_with_no_card(self):
        self.signed_in()
        self.fake.key_scopes = {"ondoKeyId_old": ["trade"]}
        self.ondo._save_session(OWNER, apiKey={"keyId": "ondoKeyId_old", "secret": "s"})
        self.ondo.deposit_plan(OWNER, "10")
        self.assertEqual(self.butler.calls, [])
        self.assertEqual(list(self.fake.key_scopes), ["ondoKeyId_2"])
        self.assertEqual(self.fake.deleted_keys, ["ondoKeyId_old"])

    def test_a_deposit_with_no_usable_key_and_no_session_asks_for_login_and_makes_nothing(self):
        self.signed_in()
        self.fake.key_scopes = {"ondoKeyId_old": ["trade"]}
        self.ondo._save_session(OWNER, apiKey={"keyId": "ondoKeyId_old", "secret": "s"})
        self.lapse()
        self.assertIn("run `login`", self.refused(self.ondo.deposit_plan, OWNER, "10"))
        self.assertEqual((self.fake.posts("/v1/provision_address"), self.fake.posts("/v1/api_keys")), ([], []))

    def test_a_key_deleted_at_ondo_is_replaced_once(self):
        self.signed_in()
        self.fake.key_scopes.clear()
        self.ondo.deposit_plan(OWNER, "10")
        self.assertEqual(list(self.fake.key_scopes), ["ondoKeyId_2"])
        self.assertEqual(self.vault.items[OWNER]["session"]["apiKey"]["keyId"], "ondoKeyId_2")

    def test_the_account_keeps_one_key_after_a_lost_vault_and_another_sign_in(self):
        self.signed_in()
        self.fake.key_names["ondoKeyId_mine"] = "my bot"
        self.fake.key_scopes["ondoKeyId_mine"] = ["trade"]
        self.vault.items[OWNER]["session"].pop("apiKey")
        self.ondo._SESSIONS.clear()
        self.butler.approve(self.ondo.login(OWNER, False))
        self.ondo.login(OWNER, False)
        self.ondo.login(OWNER, False)
        self.assertEqual(sorted(self.fake.key_scopes), ["ondoKeyId_2", "ondoKeyId_mine"])
        self.assertEqual(self.fake.deleted_keys, ["ondoKeyId_1"])
        self.assertEqual(len(self.fake.posts("/v1/api_keys")), 1)

    def test_a_key_that_cannot_be_kept_is_deleted_and_none_is_made_in_a_teardown(self):
        self.signed_in()
        self.vault.items[OWNER]["session"].pop("apiKey")
        self.ondo._SESSIONS.clear()
        real = self.ondo._vault
        def failing(cmd, owner, *args, send=None):
            if cmd == "set" and "apiKey" in (send or ""):
                raise self.ondo.Refused("vault refused")
            return real(cmd, owner, *args, send=send)
        self.ondo._vault = failing
        self.assertRaises(self.ondo.Refused, self.ondo._ensure_api_key, OWNER, "jwt")
        self.assertEqual(self.fake.deleted_keys, ["ondoKeyId_2"])
        self.ondo._vault = real
        self.ondo.KEYS_PERSIST = False
        try:
            self.assertEqual(self.ondo._ensure_api_key(OWNER, "jwt"), {"apiKeyScopes": []})
        finally:
            self.ondo.KEYS_PERSIST = True
        self.assertEqual(len(self.fake.posts("/v1/api_keys")), 1)

    def test_a_key_ondo_refuses_to_withdraw_with_is_not_offered_again(self):
        self.signed_in()
        self.in_book()
        self.fake.key_scopes["ondoKeyId_1"] = ["trade"]
        self.lapse()
        self.assertIn("run `login`", self.refused(self.ondo.withdraw, OWNER, "50", None, "k:withdraw"))
        self.assertEqual(self.vault.items[OWNER]["session"]["apiKey"]["scopes"], ["trade"])
        self.assertEqual(self.ondo.key_status(OWNER)["action"], "login")
        self.assertEqual(self.fake.posts("/v1/withdraw"), [])

    def test_a_sign_in_ondo_gives_no_key_does_nothing_and_a_retry_needs_no_card(self):
        self.fake.grants_api_keys = False
        self.butler.approve(self.ondo.login(OWNER, True))
        self.assertIn("no API key", self.refused(self.ondo.login, OWNER, True))
        self.assertIn("no API key", self.refused(self.ondo.account, OWNER))
        self.assertEqual(set(self.fake.auth) - {None, "session"}, set())
        self.assertEqual([c[1] for c in self.fake.calls if c[0] == "GET" and c[1].startswith("/v1/perps")], [])
        self.fake.grants_api_keys = True
        self.assertEqual(self.ondo.account(OWNER)["exists"], True)
        self.assertEqual(len(self.fake.posts("/v1/auth/erc-4361/login/complete_challenge")), 1)
        self.assertEqual(len(self.fake.posts("/v1/agreement")), 1)

    def test_a_lapsed_session_with_no_key_needs_a_new_card(self):
        self.signed_in()
        self.vault.items[OWNER]["session"].pop("apiKey")
        self.ondo._SESSIONS.clear()
        self.lapse()
        self.assertEqual(self.ondo.key_status(OWNER)["action"], "login")
        unread = self.ondo.account(OWNER)
        self.assertEqual((unread["unreadable"], unread["needsApproval"]), (True, True))
        self.assertIn("Sign Butler in", unread["card"])
        self.butler.approve(unread)
        self.assertEqual(self.ondo.account(OWNER)["exists"], True)


class ForDutiesTest(OndoTest):
    """`ready`, `position` and the one-step `open`: the steps every Ondo duty needs."""

    def setUp(self):
        super().setUp()
        self.ondo.IN_DUTY = True
        self.butler.auto = True

    def broke(self):
        self.fake.balance.update(availableMargin="0", withdrawableMargin="0", marginBalance="0", walletBalance="0")

    def mk(self, key, kind, attempt):
        return self.ondo._money_key(OWNER, key, kind, attempt)

    def ready(self, need="50", deposit=None, key="d1:setup"):
        argv = ["ready", "--need", need, "--key", key, "--accept-terms"] + (["--deposit", deposit] if deposit else [])
        return self.ondo.main(argv)

    def test_ready_signs_in_and_answers_ready_when_the_account_covers_the_need(self):
        got = self.ready()
        self.assertEqual((got["status"], got["availableUsd"]), ("ready", 1000.0))
        self.assertEqual(self.fake.signer, OWNER)
        self.assertEqual(self.butler.trades, [])

    def test_ready_deposits_once_then_only_reads_until_ondo_credits_it(self):
        self.broke()
        got = self.ready()
        self.assertEqual((got["status"], got["depositUsd"]), ("depositing", 51.5))
        trade = self.butler.trades[0]
        opt = lambda name: trade[trade.index(name) + 1]
        self.assertEqual((opt("--amount-in"), opt("--chain-out"), opt("--idempotency-key")), ("51.5", "1", self.mk("d1:setup", "deposit", 0)))
        self.assertEqual(opt("--recipient"), self.fake.deposit_addresses[0]["address"])
        self.assertEqual(self.ready()["status"], "crediting")
        self.fake.balance["availableMargin"] = "51"
        self.assertEqual(self.ready()["status"], "ready")
        self.assertEqual(len(self.butler.trades), 1)

    def test_a_main_wallet_deposit_is_recorded_before_the_send_and_dropped_when_refused(self):
        self.broke()
        seen = []
        self.butler.trade_answer = lambda argv: (seen.append(self.ondo.transit_records(OWNER)),
                                                 {"status": "refused", "code": "wallet_short"})[1]
        self.assertEqual(self.ready(deposit="30")["status"], "waiting_funds")
        self.assertEqual([(r["kind"], r["usd"]) for r in seen[0]], [("deposit", "30")])
        self.assertEqual(self.ondo.transit_records(OWNER), [])
        self.butler.trade_answer = None
        self.assertEqual(self.ready(deposit="30")["status"], "depositing")
        self.assertEqual([(r["kind"], r["usd"]) for r in self.ondo.transit_records(OWNER)], [("deposit", "30")])

    def test_ready_tries_a_new_key_when_the_wallet_could_not_cover_the_send_yet(self):
        self.broke()
        self.butler.trade_answer = lambda argv: {"status": "refused", "code": "wallet_short"}
        self.assertEqual(self.ready(deposit="30")["status"], "waiting_funds")
        self.butler.trade_answer = None
        self.assertEqual(self.ready(deposit="30")["status"], "depositing")
        keys = [t[t.index("--idempotency-key") + 1] for t in self.butler.trades]
        self.assertEqual(keys, [self.mk("d1:setup", "deposit", 0), self.mk("d1:setup", "deposit", 1)])
        self.assertEqual(self.butler.trades[1][self.butler.trades[1].index("--amount-in") + 1], "30")

    def test_ready_reports_a_card_a_declined_deposit_and_a_credit_that_never_came(self):
        self.broke()
        self.butler.auto = False
        self.ondo.IN_DUTY = False
        self.butler.approve(self.ondo.login(OWNER, True))
        self.ondo.login(OWNER, True)
        # First the wallet becomes its account's withdrawal address: a card in a chat.
        address = self.ondo.ready(OWNER, "50", None, "c1")
        self.assertEqual((address["status"], address["needsApproval"]), ("withdrawal_address", True))
        self.assertEqual(self.butler.trades, [])
        self.butler.approve(address)
        self.assertEqual(self.ondo.ready(OWNER, "50", None, "c1")["status"], "deposit_card")
        self.assertEqual(self.ondo.ready(OWNER, "50", None, "c1")["status"], "deposit_card")
        self.butler.ledger[self.mk("c1", "deposit", 0)] = {"state": "manual", "approvalStatus": "rejected"}
        self.assertEqual(self.ondo.ready(OWNER, "50", None, "c1")["status"], "deposit_failed")
        self.butler.ledger[self.mk("c1", "deposit", 0)] = {"state": "executed"}
        book = json.loads(pathlib.Path(self.ondo.READY_FILE).read_text())
        book[f"{OWNER}:c1"]["sent"]["at"] -= 91 * 60
        pathlib.Path(self.ondo.READY_FILE).write_text(json.dumps(book))
        self.assertEqual(self.ondo.ready(OWNER, "50", None, "c1")["status"], "short")
        self.assertEqual(len(self.butler.trades), 1)

    def test_ready_never_sends_twice_even_with_its_file_lost(self):
        self.broke()
        self.ready()
        os.remove(self.ondo.READY_FILE)
        self.ready()
        keys = {t[t.index("--idempotency-key") + 1] for t in self.butler.trades}
        self.assertEqual(keys, {self.mk("d1:setup", "deposit", 0)})

    def duty_wallet(self, base="0", eth="0"):
        self.butler.wallets = [{"walletId": "w-duty", "address": self.ondo.checksum(OWNER), "boundDutyId": "d1",
                                "status": "active", "chainType": "ethereum",
                                "balances": [{"chainId": 8453, "symbol": "USDC", "amount": base},
                                             {"chainId": 1, "symbol": "USDC", "amount": eth}]}]

    def balance(self, chain, amount):
        for b in self.butler.wallets[0]["balances"]:
            if b["chainId"] == chain:
                b["amount"] = amount

    def test_a_duty_wallet_bridges_to_itself_then_sends_to_ondo_with_no_card(self):
        self.broke()
        self.duty_wallet(base="30")
        got = self.ready(deposit="25")
        self.assertEqual(got["status"], "bridging")
        bridge = self.butler.trades[0]
        opt = lambda argv, name: argv[argv.index(name) + 1] if name in argv else None
        # To the wallet's own address on Ethereum: no --recipient, so no card.
        self.assertEqual((opt(bridge, "--chain-in"), opt(bridge, "--chain-out"), opt(bridge, "--amount-in"),
                          opt(bridge, "--recipient"), opt(bridge, "--wallet")), ("8453", "1", "25", None, "w-duty"))
        self.assertEqual(self.ready(deposit="25")["status"], "bridging")  # the bridge ran; USDC not on Ethereum yet
        self.balance(8453, "5")
        self.balance(1, "24.80")
        got = self.ready(deposit="25")
        self.assertEqual((got["status"], got["depositUsd"]), ("depositing", 24.8))
        send = self.butler.sends[0]
        self.assertEqual((opt(send, "--wallet"), opt(send, "--to"), opt(send, "--chain-id"), opt(send, "--amount")),
                         ("w-duty", self.fake.deposit_addresses[0]["address"], "1", "24.8"))
        self.assertEqual(self.ready(deposit="25")["status"], "crediting")
        self.fake.balance["availableMargin"] = "24.6"
        self.assertEqual(self.ready(need="20", deposit="25")["status"], "ready")
        self.assertEqual((len(self.butler.trades), len(self.butler.sends)), (1, 1))
        self.assertTrue(all("--recipient" not in t for t in self.butler.trades))

    def test_a_bridge_that_answers_nothing_three_times_running_fails_the_deposit(self):
        # Staging, 2026-12-01: acp trade printed nothing and the duty read `bridging` for twenty minutes.
        self.broke()
        self.duty_wallet(base="30")
        self.butler.trade_answer = lambda argv: {}
        self.assertEqual([self.ready(deposit="25")["status"] for _ in range(2)], ["bridging", "bridging"])
        got = self.ready(deposit="25")
        self.assertEqual(got["status"], "deposit_failed")
        self.assertIn("answered nothing", got["why"])
        self.assertEqual(len(self.butler.trades), 3)

    def test_any_answer_from_the_bridge_starts_the_silent_count_again(self):
        self.broke()
        self.duty_wallet(base="30")
        self.butler.trade_answer = lambda argv: {}
        self.ready(deposit="25")
        self.ready(deposit="25")
        self.butler.trade_answer = lambda argv: {"status": "unknown_outcome"}
        self.assertEqual(self.ready(deposit="25")["status"], "bridging")
        self.butler.trade_answer = lambda argv: {}
        self.assertEqual([self.ready(deposit="25")["status"] for _ in range(2)], ["bridging", "bridging"])
        self.assertEqual(self.ready(deposit="25")["status"], "deposit_failed")

    def test_a_small_need_bridges_at_least_the_two_dollar_minimum(self):
        # Staging, 2026-12-16: a $1.50 margin bridged $1.56 and the bridge refused it under $2.
        self.broke()
        self.duty_wallet(base="50")
        self.assertEqual(self.ready(need="1.5")["status"], "bridging")
        trade = self.butler.trades[0]
        self.assertEqual(trade[trade.index("--amount-in") + 1], "2")

    def test_a_duty_wallet_under_the_two_dollar_minimum_waits(self):
        self.broke()
        self.duty_wallet(base="1.8")
        self.assertEqual(self.ready(need="1.5")["status"], "waiting_funds")
        self.assertEqual(self.butler.trades, [])

    def test_a_duty_wallet_already_on_ethereum_sends_without_bridging(self):
        self.broke()
        self.duty_wallet(eth="30")
        self.assertEqual(self.ready(deposit="25")["status"], "depositing")
        self.assertEqual((self.butler.trades, len(self.butler.sends)), ([], 1))
        self.assertEqual(self.butler.sends[0][self.butler.sends[0].index("--amount") + 1], "25")

    def test_a_duty_wallet_s_own_send_records_its_balance_before_the_send_and_the_deposit_address(self):
        self.broke()
        self.duty_wallet(eth="30.123456")
        self.ready(deposit="25")
        rec = self.ondo.transit_records(OWNER)[0]
        self.assertEqual((rec["kind"], rec["wallet"]["balance"]), ("deposit", 30.123456))
        self.assertLessEqual(rec["wallet"]["at"], rec["at"])
        self.assertEqual(self.ondo.deposit_to(OWNER), [{"chainId": 1, "address": self.fake.deposit_addresses[0]["address"]}])

    def test_an_acp_deposit_notes_the_trade_id_it_answered(self):
        self.broke()
        self.butler.trade_answer = lambda argv: {"status": "executed", "executed": True, "tradeId": "trade-9"}
        self.assertEqual(self.ready(deposit="30")["status"], "depositing")
        self.assertEqual([(r["kind"], r.get("tradeId")) for r in self.ondo.transit_records(OWNER)],
                         [("deposit", "trade-9")])

    def test_a_chat_wait_carries_the_trade_id_when_given(self):
        real = self.ondo.subprocess.Popen
        self.ondo.subprocess.Popen = lambda *a, **k: types.SimpleNamespace(pid=4242)
        self.addCleanup(lambda: setattr(self.ondo.subprocess, "Popen", real))
        self.run_cli("wait-deposit", "--amount", "20", "--trade-id", "t-1")
        self.assertEqual([(r["source"], r.get("tradeId")) for r in self.ondo.transit_records(OWNER)], [("wait", "t-1")])

    def test_a_duty_wallet_with_nothing_yet_waits_and_never_resends(self):
        self.broke()
        self.duty_wallet()
        self.assertEqual(self.ready()["status"], "waiting_funds")
        self.assertEqual((self.butler.trades, self.butler.sends), ([], []))
        self.duty_wallet(eth="60")
        self.ready()
        os.remove(self.ondo.READY_FILE)
        self.ready()
        keys = {s[s.index("--idempotency-key") + 1] for s in self.butler.sends}
        self.assertEqual(keys, {self.mk("d1:setup", "deposit", 0)})

    def test_a_duty_on_the_main_wallet_still_deposits_in_one_bridge_to_ondo(self):
        self.broke()
        self.ondo.ON_MAIN = True
        self.duty_wallet(eth="60")
        self.ondo.ready(OWNER, "50", None, "m1", True)
        self.assertEqual(self.butler.sends, [])
        self.assertIn("--recipient", self.butler.trades[0])

    def deposit_trade(self, flag):
        self.broke()
        self.ondo.ON_MAIN = True
        self.duty_wallet(eth="60")
        env = {k: v for k, v in os.environ.items() if k != "BUTLER_TRADE_PURPOSE"}
        if flag is not None:
            env["BUTLER_TRADE_PURPOSE"] = flag
        saved = dict(os.environ)
        os.environ.clear()
        os.environ.update(env)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        self.ondo.ready(OWNER, "50", None, "m1", True)
        return self.butler.trades[0]

    def test_a_ready_deposit_carries_the_purpose_flags_only_when_the_gate_is_1(self):
        argv = self.deposit_trade("1")
        self.assertEqual(argv[-4:], ["--purpose", "deposit", "--venue", "Ondo Perps"])

    def test_a_ready_deposit_is_unchanged_without_the_gate(self):
        argv = self.deposit_trade(None)
        self.assertNotIn("--purpose", argv)
        self.assertNotIn("--venue", argv)
        self.assertEqual(argv[-2], "--idempotency-key")

    def test_nothing_is_deposited_until_the_wallet_is_its_accounts_withdrawal_address(self):
        # Staging, 2026-12-01: Cloudflare blocked adding the address, the deposit went in anyway,
        # and the duty's delete could never bring the money back out.
        self.broke()
        self.duty_wallet(eth="60")
        real = self.ondo._http

        def blocked(method, path, body=None, token=None, api_key=None, timeout=20):
            if "address_book/" in path:
                raise self.ondo.Refused("Ondo Perps answered 403 with something that is not JSON; nothing is known from it")
            return real(method, path, body, token=token, api_key=api_key, timeout=timeout)
        self.ondo._http = blocked
        got = self.ready()
        self.assertEqual(got["status"], "withdrawal_address")
        self.assertIn("403", got["why"])
        self.assertEqual((self.butler.trades, self.butler.sends), ([], []))
        self.ondo._http = real
        self.assertEqual(self.ready()["status"], "depositing")
        self.assertEqual(self.fake.address_book[0]["withdrawalAddress"], self.ondo.checksum(OWNER))

    def test_a_funded_account_with_no_withdrawal_address_gets_one_before_ready(self):
        # A duty that deposited before this check (or was funded another way) must still add it
        # while it runs: a duty being deleted no longer signs by itself.
        self.ready()
        self.fake.address_book.clear()
        pathlib.Path(self.ondo.READY_FILE).unlink()
        got = self.ready()
        self.assertEqual(got["status"], "ready")
        self.assertEqual([e["withdrawalAddress"] for e in self.fake.address_book], [self.ondo.checksum(OWNER)])
        self.fake.calls.clear()
        self.ready()
        self.assertEqual([c for c in self.fake.calls if "address_book" in c[1]], [])  # checked once, then remembered

    def test_session_only_calls_carry_the_key_headers_so_cloudflare_lets_them_through(self):
        self.ready()
        self.fake.address_book.clear()
        self.fake.both = []
        self.ondo._ensure_withdrawal_address(OWNER)
        # The address-book read runs on the key alone; the two session-only calls carry both.
        self.assertEqual(self.fake.both, ["/v1/auth/erc-4361/address_book/get_challenge",
                                          "/v1/auth/erc-4361/address_book/complete_challenge"])

    def test_two_wallets_passing_the_same_key_never_share_a_bridge(self):
        # Staging, 2026-12-01: two NVDA duties both passed --key ondo-nvda-long:setup; the ledger is
        # the owner's, so the second got the first's executed bridge back and moved nothing.
        other = "0x" + "4a" * 20
        self.assertNotEqual(self.ondo._money_key(OWNER, "ondo-nvda-long:setup", "bridge", 0),
                            self.ondo._money_key(other, "ondo-nvda-long:setup", "bridge", 0))
        long_key = self.ondo._money_key(OWNER, "x" * 200, "bridge", 0)
        self.assertLessEqual(len(long_key), 128)
        self.assertTrue(re.fullmatch(r"[A-Za-z0-9:_.-]+", self.ondo._money_key(OWNER, "a key/with @odd", "bridge", 0)))

    def test_an_executed_row_older_than_the_attempt_is_an_earlier_trade_and_is_placed_again(self):
        self.broke()
        self.duty_wallet(base="15")
        self.assertEqual(self.ready(deposit="15")["status"], "bridging")
        first = self.butler.trades[0][self.butler.trades[0].index("--idempotency-key") + 1]
        # The ledger answers with a row an hour older than this bridge: someone else's trade.
        self.butler.ledger[first] = {"state": "executed", "updatedAt": "2020-01-01T00:00:00Z"}
        self.assertEqual(self.ready(deposit="15")["status"], "bridging")
        self.assertEqual(self.ready(deposit="15")["status"], "bridging")
        keys = [t[t.index("--idempotency-key") + 1] for t in self.butler.trades]
        self.assertEqual(keys, [first, self.mk("d1:setup", "bridge", 1)])

    def test_ready_keeps_a_running_duty_s_entry_and_drops_ones_unused_for_90_days(self):
        now = time.time()
        stale = {"sent": {"key": "k", "amount": 5, "at": 1}, "at": now - 91 * 86400}
        legacy = {"withdrawalAddress": True}
        ours = {"withdrawalAddress": True, "at": now - 2 * 86400}
        slot = f"{OWNER}:d1:setup"
        pathlib.Path(self.ondo.READY_FILE).write_text(json.dumps({"0xold:k": stale, "0xlegacy:k": legacy, slot: ours}))
        self.assertEqual(self.ready()["status"], "ready")
        book = json.loads(pathlib.Path(self.ondo.READY_FILE).read_text())
        self.assertEqual(sorted(book), sorted(["0xlegacy:k", slot]))
        self.assertGreaterEqual(book["0xlegacy:k"]["at"], now)
        self.assertGreaterEqual(book[slot]["at"], now)  # touched though nothing else changed
        self.assertTrue(book[slot]["withdrawalAddress"])

    def test_platforms_are_refreshed_after_a_change_and_after_a_credit_never_after_a_replay(self):
        spawned = []
        self.ondo._spawn = spawned.append
        self.ready()
        self.assertEqual(spawned, [])  # nothing changed: no deposit, no order
        args = ["open", "--market", "NVDA", "--side", "long", "--margin", "20", "--leverage", "2", "--key", "d1:open:0"]
        self.ondo.main(args)
        self.assertEqual(spawned, [["bevo-platforms", "sync", "--venue", self.ondo.HUB_NAME, "--wallet", self.ondo.checksum(OWNER)]])
        self.ondo.main(args)
        self.assertEqual(len(spawned), 1)
        self.broke()
        self.duty_wallet(eth="60")
        self.ready(key="d1:s2")
        self.fake.balance["availableMargin"] = "60"
        self.ready(key="d1:s2")
        self.ready(key="d1:s2")
        self.assertEqual(len(spawned), 2)

    def test_position_works_out_the_result_on_margin_and_on_price_and_the_fills_since(self):
        self.ready()
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "long", "netQuantity": "1", "averageEntryPrice": "100",
                                "markPrice": "102", "leverage": "2", "unrealizedPnl": "2", "usedMargin": "50"}]
        got = self.ondo.main(["position", "--market", "NVDA"])
        self.assertEqual((got["held"], got["pnlPctOfMargin"], got["movePct"]), (True, 4.0, 2.0))
        self.fake.positions = []
        self.fake.fills = [{"time": "2026-12-01T10:00:00Z", "market": "NVDA-USD.P", "price": "100", "size": "1", "pnl": "0", "fee": "0.05"},
                           {"time": "2026-12-01T12:00:00Z", "market": "NVDA-USD.P", "price": "105", "size": "1", "pnl": "5", "fee": "0.05"}]
        since = str(datetime.datetime(2026, 12, 1, 11, tzinfo=datetime.timezone.utc).timestamp())
        got = self.ondo.main(["position", "--market", "NVDA", "--since", since])
        self.assertEqual((got["held"], got["realizedSince"]),
                         (False, {"fills": 1, "realizedPnlUsd": 5.0, "feesUsd": 0.05, "closedSize": 1.0}))

    def test_open_by_margin_quotes_and_opens_in_one_step_with_its_stops_at_ondo(self):
        self.ready()
        got = self.ondo.main(["open", "--market", "NVDA", "--side", "long", "--margin", "20", "--leverage", "2",
                              "--take-profit-pct", "5", "--stop-loss-pct", "3", "--key", "d1:open:0"])
        self.assertEqual(got["done"], True)
        body = self.fake.posts("/v1/perps/orders")[0][2]
        # 2x on margin: +5% is a 2.5% move, -3% a 1.5% move, from the expected fill (the 100.00 ask).
        self.assertEqual((body["takeProfit"], body["stopLoss"]), ({"triggerPrice": "102.5"}, {"triggerPrice": "98.5"}))
        self.assertEqual(body["size"], "0.4")
        self.fake.balance["availableMargin"] = "0"
        again = self.ondo.main(["open", "--market", "NVDA", "--side", "long", "--margin", "20", "--leverage", "2",
                                "--take-profit-pct", "5", "--key", "d1:open:0"])
        self.assertEqual(again["replayed"], True)
        self.assertEqual(len(self.fake.posts("/v1/perps/orders")), 1)

    def test_open_by_margin_on_price_and_refusals_send_nothing(self):
        self.ready()
        self.ondo.main(["open", "--market", "NVDA", "--side", "short", "--margin", "20", "--leverage", "2",
                        "--take-profit-pct", "5", "--pct-of", "price", "--key", "d1:open:1"])
        body = self.fake.posts("/v1/perps/orders")[0][2]
        self.assertEqual(body["takeProfit"], {"triggerPrice": "94.9"})  # 5% under the 99.90 bid
        self.fake.balance["availableMargin"] = "5"
        self.ondo.main(["open", "--market", "NVDA", "--side", "long", "--margin", "20", "--leverage", "2",
                        "--key", "d1:open:2"])
        self.assertEqual(len(self.fake.posts("/v1/perps/orders")), 2)
        self.assertIn("give one way", self.refused(self.ondo.main, ["open", "--market", "NVDA", "--side", "long", "--size", "1",
                                                                     "--worst-price", "100.5", "--leverage", "2",
                                                                     "--stop-loss-pct", "3", "--key", "d1:open:3"]))
        self.assertEqual(len(self.fake.posts("/v1/perps/orders")), 2)


BEVO_PY = (pathlib.Path(os.environ.get("VIRTUALS_AGENT") or pathlib.Path.home() / "virtuals" / "virtuals-agent")
           / "src" / "integrations" / "butler" / "bin" / "py" / "bevo.py")


class EnvelopeTest(OndoTest):
    """What a duty's `bevo.run` makes of the helper: `ok` is read before `status`, so a step word
    ("ready", an order's "open", a withdrawal's "pending") is never a failure, and a refusal is."""

    def emitted(self, answer=None, refusal=None):
        def main(argv):
            if refusal:
                raise self.ondo.Refused(refusal)
            return answer
        self.ondo.main = main
        lines = []
        code = self.ondo.cli(["anything"], write=lines.append)
        return code, json.loads(lines[-1])

    def test_an_answer_carries_ok_true_and_keeps_its_own_fields(self):
        code, out = self.emitted({"status": "ready", "availableUsd": 44.98})
        self.assertEqual((code, out), (0, {"ok": True, "status": "ready", "availableUsd": 44.98}))
        self.assertEqual(self.emitted([1, 2])[1], {"ok": True, "data": [1, 2]})

    def test_a_refusal_is_an_envelope_on_stdout_and_still_its_line_on_stderr(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, out = self.emitted(refusal="not opened: the market is shut. Nothing was sent")
        self.assertEqual((code, out["ok"], out["error"]["code"]), (1, False, "refused"))
        self.assertIn("Nothing was sent", out["error"]["message"])
        self.assertEqual(err.getvalue(), "error: not opened: the market is shut. Nothing was sent\n")

    @unittest.skipUnless(BEVO_PY.exists(), "virtuals-agent's bevo.py is not checked out beside this repo")
    def test_bevo_run_reads_every_step_word_as_ok_and_a_refusal_as_not(self):
        spec = importlib.util.spec_from_file_location("bevo_for_test", BEVO_PY)
        bevo = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(BEVO_PY.parent))
        try:
            spec.loader.exec_module(bevo)
        except Exception as e:  # noqa: BLE001 - bevo.py needs a duty's environment to load
            self.skipTest(f"bevo.py does not load here: {e}")
        finally:
            sys.path.remove(str(BEVO_PY.parent))
        if not hasattr(bevo, "_result"):
            self.skipTest("this bevo.py predates bevo.run's envelope reading; point VIRTUALS_AGENT at a dev checkout")
        for answer in ({"status": "ready"}, {"status": "depositing"}, {"status": "open", "done": True},
                       {"status": "pending", "withdrawalId": "w1"}, {"held": False}):
            _, out = self.emitted(answer)
            r = bevo._result(0, json.dumps(out).encode(), b"", timed_out=False, not_started=None)
            self.assertIs(r.ok, True, answer)
            self.assertEqual(r.status, answer.get("status"))
        _, out = self.emitted(refusal="no Ondo account is signed in")
        r = bevo._result(1, json.dumps(out).encode(), b"error: no Ondo account is signed in\n", timed_out=False,
                         not_started=None)
        self.assertIs(r.ok, False)
        self.assertIn("no Ondo account", r.message)


class DutyTest(OndoTest):
    """A duty signs with its own wallet: at once when the owner set it to, on their card when not."""

    OPEN = ["open", "--market", "NVDA", "--side", "long", "--size", "5", "--leverage", "5", "--worst-price", "100.5",
            "--key", "k:open"]

    def setUp(self):
        super().setUp()
        self.ondo.IN_DUTY = True
        self.butler.auto = True

    def test_a_duty_opens_its_wallets_account_trades_and_withdraws_with_no_card(self):
        login = self.ondo.main(["login", "--accept-terms"])
        self.assertEqual((login["done"], login["withdrawalAddress"]), (True, "added"))
        self.assertEqual(self.fake.signer, OWNER)
        opened = self.ondo.main(self.OPEN)
        self.assertEqual((opened["done"], opened["action"]), (True, "open"))
        self.assertEqual(len(self.fake.posts("/v1/perps/orders")), 1)
        out = self.ondo.main(["withdraw", "--amount", "50", "--key", "k:withdraw"])
        self.assertEqual((out["done"], out["to"]), (True, self.ondo.checksum(OWNER)))
        self.assertEqual(self.fake.address_book[0]["withdrawalAddress"], self.ondo.checksum(OWNER))
        self.assertEqual(self.butler.cards, {})
        signed = [c[:3] for c in self.butler.calls if "--auto-execute" in c]
        # The sign-in and the withdrawal address, both at sign-in; then the order and the withdrawal.
        self.assertEqual(signed, [["acp", "wallet", "sign-message"], ["acp", "wallet", "sign-message"],
                                  ["bevo-wallet", "sign-typed-data", "--data"],
                                  ["bevo-wallet", "sign-typed-data", "--data"]])

    def test_platforms_are_refreshed_once_when_a_filed_withdrawal_finishes(self):
        spawned = []
        self.ondo._spawn = spawned.append
        sync = ["bevo-platforms", "sync", "--venue", self.ondo.HUB_NAME, "--wallet", self.ondo.checksum(OWNER)]
        self.ondo.main(["login", "--accept-terms"])
        self.ondo.main(["withdraw", "--amount", "50", "--key", "k:withdraw"])
        self.assertEqual(spawned, [sync])  # at `confirm`, while Ondo still has it pending
        row = {"withdrawal_id": "w1", "size": "50", "coin": "USDC", "status": "pending", "time": iso(0)}
        self.fake.withdrawal_rows = [row]
        self.ondo.main(["withdrawals"])
        self.assertEqual(len(spawned), 1)
        row["status"] = "complete"
        self.assertEqual(self.ondo.main(["withdrawals"])["withdrawals"][0]["status"], "complete")
        self.assertEqual(spawned, [sync, sync])
        self.ondo.main(["withdrawals"])
        self.assertEqual(len(spawned), 2)

    def test_the_first_withdrawals_read_of_a_wallet_refreshes_nothing_for_old_withdrawals(self):
        spawned = []
        self.ondo._spawn = spawned.append
        self.ondo.main(["login", "--accept-terms"])
        self.fake.withdrawal_rows = [{"withdrawal_id": "old", "size": "5", "status": "complete", "time": iso(2 * 86400)}]
        self.ondo.main(["withdrawals"])
        self.ondo.main(["withdrawals"])
        self.assertEqual(spawned, [])
        # Ondo's live answer spells it WITHDRAWAL_PENDING / WITHDRAWAL_SUCCESS (2026-11-30); its docs say failure.
        self.fake.withdrawal_rows.append({"withdrawal_id": "new", "size": "7", "status": "WITHDRAWAL_PENDING", "time": iso(0)})
        self.ondo.main(["withdrawals"])
        self.fake.withdrawal_rows[1]["status"] = "WITHDRAWAL_SUCCESS"
        self.ondo.main(["withdrawals"])
        self.assertEqual(len(spawned), 1)
        self.fake.withdrawal_rows.append({"withdrawal_id": "bad", "size": "9", "status": "pending", "time": iso(60)})
        self.ondo.main(["withdrawals"])
        self.fake.withdrawal_rows[2]["status"] = "failure"
        self.ondo.main(["withdrawals"])
        self.assertEqual(len(spawned), 2)

    def test_points_reads_each_season_on_the_api_key_and_a_rank_of_minus_one_is_off_the_board(self):
        self.ondo.main(["login", "--accept-terms"])
        self.fake.points[2] = {"rank": 812, "username": "example-board-name-0001", "updatedUnix": 1797397260,
                               "totalPoints": 1250, "tradingPoints": 1200, "alphaStratPoints": 0, "marketBoostPoints": 0,
                               "bonusPoints": 0, "referralPoints": 50, "volumePoints": 1150, "oiPoints": 50}
        self.fake.calls.clear()
        self.fake.auth.clear()
        got = self.ondo.main(["points"])
        self.assertEqual([c[1] for c in self.fake.calls],
                         ["/v1/points/rank?season=1", "/v1/points/rank?season=2", "/v1/points/rank?season=3"])
        self.assertEqual(set(self.fake.auth), {"api-key"})
        one, two = got["seasons"]
        self.assertEqual((one["season"], one["current"], one["rank"], one["points"]["total"]), (1, False, None, 0))
        self.assertNotIn("volume", one["points"])
        self.assertEqual((two["season"], two["current"], two["rank"]), (2, True, 812))
        self.assertEqual(two["points"], {"total": 1250, "volume": 1150, "openInterest": 50, "trading": 1200,
                                         "referral": 50, "bonus": 0, "marketBoost": 0, "alphaStrat": 0})
        self.assertEqual(two["updatedAt"], "2026-12-16T05:01:00Z")
        self.assertEqual(got["boardName"], "example-board-name-0001")

    def test_points_picks_up_a_season_ondo_opens_and_calls_it_current(self):
        self.ondo.main(["login", "--accept-terms"])
        self.fake.point_seasons = 3
        got = self.ondo.main(["points"])
        self.assertEqual([(s["season"], s["current"]) for s in got["seasons"]], [(1, False), (2, False), (3, True)])
        self.assertEqual(self.fake.calls[-1][1], "/v1/points/rank?season=4")

    def test_points_refused_on_a_known_season_is_an_error_not_a_shorter_list(self):
        self.ondo.main(["login", "--accept-terms"])
        self.fake.point_seasons = 1
        with self.assertRaises(self.ondo.ApiError):
            self.ondo.main(["points"])

    def test_points_without_an_account_reads_nothing(self):
        got = self.ondo.main(["points"])
        self.assertFalse(got["exists"])
        self.assertEqual(got["login"]["action"], "open-account")
        self.assertFalse([c for c in self.fake.calls if c[1].startswith("/v1/points")])

    def test_withdrawals_are_newest_first_and_only_the_last_30_days_are_kept(self):
        spawned = []
        self.ondo._spawn = spawned.append
        self.ondo.main(["login", "--accept-terms"])
        self.ondo._expect_withdrawal(OWNER)
        self.fake.withdrawal_rows = [{"withdrawal_id": f"w{d}", "size": "1", "status": "complete", "time": iso(d * 86400)}
                                     for d in (40, 0, 31, 5)]
        got = self.ondo.main(["withdrawals"])
        self.assertEqual([w["withdrawalId"] for w in got["withdrawals"]], ["w0", "w5", "w31", "w40"])
        self.assertEqual(len(spawned), 1)
        seen = json.loads(pathlib.Path(self.ondo.WITHDRAWALS_FILE).read_text())[OWNER]["seen"]
        self.assertEqual(seen, ["w0", "w5"])
        self.ondo.main(["withdrawals"])
        self.assertEqual(len(spawned), 1)  # the old ones, never kept, are not new each read

    def test_state_files_drop_wallets_unused_for_90_days_and_stamp_older_entries(self):
        now = time.time()
        old, legacy = {"seen": ["x"], "at": now - 91 * 86400}, {"seen": ["y"]}
        pathlib.Path(self.ondo.WITHDRAWALS_FILE).write_text(json.dumps({"0xold": old, "0xlegacy": legacy}))
        self.ondo.main(["login", "--accept-terms"])
        self.ondo.main(["withdrawals"])
        book = json.loads(pathlib.Path(self.ondo.WITHDRAWALS_FILE).read_text())
        self.assertEqual(sorted(book), sorted(["0xlegacy", OWNER]))
        self.assertGreaterEqual(book["0xlegacy"]["at"], now)

    def test_a_duty_adds_its_withdrawal_address_at_sign_in_so_no_withdrawal_needs_the_session(self):
        self.ondo.main(["login", "--accept-terms"])
        self.assertEqual([e["withdrawalAddress"] for e in self.fake.address_book], [self.ondo.checksum(OWNER)])
        self.lapse()
        self.fake.calls.clear()
        self.fake.auth.clear()
        out = self.ondo.main(["withdraw", "--amount", "50", "--key", "k:withdraw"])
        self.assertEqual(out["done"], True)
        self.assertEqual(set(self.fake.auth) - {None}, {"api-key"})
        self.assertEqual(self.fake.posts("/v1/auth/erc-4361/login/complete_challenge"), [])

    def test_a_duty_that_does_not_sign_by_itself_files_the_address_card_at_sign_in(self):
        self.butler.auto = False
        self.butler.approve(self.ondo.main(["login", "--accept-terms"]))
        login = self.ondo.main(["login", "--accept-terms"])
        self.assertEqual(login["done"], True)
        self.assertIn("card is with the owner", login["withdrawalAddress"])
        self.assertEqual(self.fake.address_book, [])
        pending = json.loads(pathlib.Path(self.ondo.ADDRESS_PENDING_FILE).read_text())
        self.butler.approve({"messageFile": pending["file"], "key": pending["key"]})
        self.assertIs(self.ondo._ensure_withdrawal_address(OWNER), True)
        self.assertEqual([e["withdrawalAddress"] for e in self.fake.address_book], [self.ondo.checksum(OWNER)])

    def test_a_chat_sign_in_adds_no_withdrawal_address(self):
        self.ondo.IN_DUTY = False
        self.butler.approve(self.ondo.login(OWNER, True))
        self.assertNotIn("withdrawalAddress", self.ondo.login(OWNER, True))
        self.assertEqual(self.fake.address_book, [])

    def test_a_duty_with_no_key_signs_in_again_by_itself_to_make_one(self):
        self.ondo.main(["login", "--accept-terms"])
        self.fake.key_scopes.clear()
        self.lapse()
        self.assertEqual(self.ondo.main(["account"])["exists"], True)
        self.assertEqual(len(self.fake.posts("/v1/auth/erc-4361/login/complete_challenge")), 2)

    def test_the_account_is_the_dutys_own_wallet_whatever_owner_is_passed(self):
        self.assertIn("its own wallet", self.refused(self.ondo.main, ["status", "--owner", OTHER]))
        self.assertEqual(self.ondo.main(["status", "--owner", OWNER])["wallet"], self.ondo.checksum(OWNER))

    def test_a_duty_whose_wallet_does_not_sign_by_itself_leaves_the_card_with_the_owner(self):
        self.ondo.main(["login", "--accept-terms"])
        self.butler.auto = False
        card = self.ondo.main(self.OPEN)
        self.assertEqual((card["done"], card["needsApproval"], card["filed"]), (False, True, True))
        self.assertEqual((self.butler.cards, self.fake.posts("/v1/perps/orders")), ({"k:open": None}, []))
        self.assertTrue(self.approve(card, "k:open")["done"])
        self.assertEqual(len(self.fake.posts("/v1/perps/orders")), 1)
        self.lapse()
        self.vault.items[OWNER]["session"].pop("apiKey")
        self.ondo._SESSIONS.clear()
        self.assertIn("run `login`", self.refused(self.ondo.main, ["fills"]))

    def test_a_duty_on_its_own_wallet_says_so_and_labels_its_session_the_dutys(self):
        self.ondo.main(["login", "--accept-terms"])
        status = self.ondo.main(["status"])
        self.assertEqual(status["walletScope"], "duty")
        self.assertNotIn("mainWallet", status)
        self.assertTrue(all("--duty" in args for args in self.vault.set_args))


class DutyOnMainWalletTest(OndoTest):
    """A duty with no wallet of its own signs as the owner's main wallet: the owner's own account."""

    def setUp(self):
        super().setUp()
        self.ondo.IN_DUTY = True
        self.butler.scope = "main"
        self.butler.auto = True

    def test_it_trades_the_owners_own_account_and_says_so(self):
        # The main wallet's sign-in is the owner's one card; its approvals then sign by themselves.
        self.butler.auto = False
        self.butler.approve(self.ondo.main(["login", "--accept-terms"]))
        self.assertTrue(self.ondo.main(["login", "--accept-terms"])["done"])
        self.assertEqual(self.fake.signer, OWNER)
        self.butler.auto = True
        self.butler.cards.clear()
        status = self.ondo.main(["status"])
        self.assertEqual((status["action"], status["walletScope"]), ("ready", "main"))
        self.assertIn("first note", status["mainWallet"])
        opened = self.ondo.main(DutyTest.OPEN)
        self.assertEqual((opened["done"], opened["action"]), (True, "open"))
        self.assertEqual(self.butler.cards, {})

    def test_its_session_is_the_owners_and_never_labelled_a_dutys(self):
        self.ondo.main(["login", "--accept-terms"])
        self.assertTrue(self.vault.set_args)
        self.assertFalse(any("--duty" in args for args in self.vault.set_args))

    def test_a_sign_in_the_server_does_not_sign_by_itself_waits_on_the_owners_card(self):
        self.butler.auto = False
        waiting = self.ondo.main(["login", "--accept-terms"])
        self.assertEqual((waiting["done"], waiting["needsApproval"]), (False, True))
        self.assertEqual(self.fake.posts("/v1/auth/erc-4361/login/complete_challenge"), [])
        self.butler.approve(waiting)
        self.assertTrue(self.ondo.main(["login", "--accept-terms"])["done"])


@unittest.skipUnless(shutil.which("node"), "needs node")
class SessionScriptTest(unittest.TestCase):
    """The helper against the real session.mjs, with tests/dev-signer.mjs as the vault."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault_file = pathlib.Path(self.tmp.name) / "vault.json"
        saved = {k: os.environ.get(k) for k in ("ONDO_PERPS_HOME", "ONDO_PERPS_SIGNER", "BEVO_SIGNER",
                                                "DEV_SIGNER_VAULT", "DEV_VAULT_PENDING")}
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in saved.items()])
        os.environ.update(ONDO_PERPS_HOME=self.tmp.name, BEVO_SIGNER=str(DEV_SIGNER),
                          DEV_SIGNER_VAULT=str(self.vault_file))
        os.environ.pop("ONDO_PERPS_SIGNER", None)
        os.environ.pop("DEV_VAULT_PENDING", None)
        self.ondo = load()

    def test_the_session_is_kept_in_the_vault_as_a_venue_credential(self):
        self.assertEqual(self.ondo._session(OWNER), {"owner": OWNER})
        self.ondo._save_session(OWNER, token="jwt", expirationSecs=5, apiKey={"keyId": "k", "secret": "s"})
        self.ondo._save_session(OWNER, token=None, termsAccepted=True)
        stored = json.loads(self.vault_file.read_text())[f"ondo.{OWNER}"]
        self.assertEqual(stored["kind"], "venue_credentials")
        self.assertEqual(json.loads(stored["value"]), {"session": {"expirationSecs": 5, "termsAccepted": True,
                                                                   "apiKey": {"keyId": "k", "secret": "s"}}})
        self.ondo._SESSIONS.clear()
        s = self.ondo._session(OWNER)
        self.assertEqual((s["termsAccepted"], s["apiKey"]["secret"], s.get("token")), (True, "s", None))
        with self.assertRaises(self.ondo.Refused) as e:
            self.ondo._save_session(OWNER, token="x" * 5000)
        self.assertIn("4 KB", str(e.exception))

    def test_the_status_command_reads_the_vault_and_prints_no_secret(self):
        self.ondo._save_session(OWNER, token="jwt-secret", expirationSecs=int(time.time()) + 86400, termsAccepted=True,
                                accountId="42")
        run = subprocess.run([sys.executable, str(SCRIPT), "status", "--owner", OWNER], capture_output=True, text=True)
        self.assertEqual(json.loads(run.stdout)["action"], "ready")
        self.assertNotIn("jwt-secret", run.stdout + run.stderr)

    def test_the_session_script_answers_nothing_when_run_by_hand(self):
        run = subprocess.run(["node", str(SCRIPT.parent / "session.mjs"), "read", "--owner", OWNER],
                             capture_output=True, text=True)
        self.assertEqual((run.returncode, run.stdout), (2, ""))

    def test_without_a_vault_the_helper_says_the_skill_cannot_run(self):
        os.environ.pop("BEVO_SIGNER")
        with self.assertRaises(self.ondo.Refused) as e:
            self.ondo._session(OWNER)
        self.assertIn("cannot run here", str(e.exception))


class MarketsTest(OndoTest):
    def test_the_whole_list_is_one_line_per_market_and_a_filter_gives_full_rows(self):
        short = self.ondo.markets()
        self.assertEqual(short["byKind"], {"Stock": ["NVDA (NVIDIA) 15x +1.0%"]})
        self.assertNotIn("markets", short)
        full = self.ondo.markets(search="nvidia")
        self.assertEqual(full["markets"][0]["market"], "NVDA-USD.P")
        self.assertEqual(full["markets"][0]["price"], 100.0)


class FundingHistoryTest(OndoTest):
    def test_it_adds_up_the_newest_hours_and_says_who_paid(self):
        # Newest first, as Ondo answers: shorts paid in two of the newest three hours.
        self.fake.funding_rows = [{"market": "NVDA-USD.P", "time": "2026-12-02T0%d:00:01Z" % h, "fundingRate": rate}
                                  for h, rate in ((5, "-0.00002"), (4, "0.0000125"), (3, "-0.00001"), (2, "0.0001"))]
        three = self.ondo.funding_history("NVDA", "3")
        self.assertEqual((three["market"], three["hours"], three["hoursShortsPaid"]), ("NVDA-USD.P", 3, 2))
        self.assertAlmostEqual(three["sumPct"], -0.00175)
        self.assertEqual((three["who"], three["from"], three["to"]),
                         ("shorts paid longs", "2026-12-02T03:00:01Z", "2026-12-02T05:00:01Z"))
        every = self.ondo.funding_history("NVDA", "1000")
        self.assertEqual((every["hours"], every["who"]), (4, "longs paid shorts"))
        self.assertIn("limit=1000", self.fake.calls[-1][1])

    def test_hours_outside_one_page_are_refused_before_anything_is_asked(self):
        self.fake.funding_rows = []
        for hours in ("0", "1001", "a day"):
            self.assertIn("--hours", self.refused(lambda: self.ondo.funding_history("NVDA", hours)))
        self.assertFalse([c for c in self.fake.calls if "funding_rate_history" in c[1]])


class QuoteTest(OndoTest):
    def quote(self, **kw):
        args = dict(symbol="NVDA", direction="long", usd=None, margin="100", leverage="5", limit=None,
                    stop_loss=None, take_profit=None, slippage=None)
        args.update(kw)
        return self.ondo.quote(OWNER, **args)

    def test_a_size_in_the_asset_is_quoted_as_given(self):
        self.signed_in()
        q = self.quote(margin=None, size="3")
        self.assertEqual((q["size"], q["position_usd"]), (3.0, 300.0))
        self.assertIn("exactly one", self.refused(lambda: self.quote(size="3")))

    def test_a_market_long_is_sized_bounded_and_given_its_liquidation_line(self):
        self.signed_in()
        q = self.quote()
        self.assertTrue(q["tradeable"], q["reasons"])
        self.assertEqual((q["size"], q["position_usd"], q["margin_usd"]), (5.0, 500.0, 100.0))
        self.assertEqual(q["worst_price"], 100.5)
        # Ondo's 5 bps taker fee plus our builder fee on 500: 50 bps over 5x, which is the 10 bps cap.
        self.assertEqual(q["fee_usd"], 0.75)
        self.assertEqual(q["account"], {"equityUsd": 1000.0, "availableUsd": 1000.0, "positions": []})
        # 1000 of equity behind 5 NVDA at 100: the position alone cannot be liquidated.
        self.assertIsNone(q["liquidation_price_est"])
        self.assertIn("no liquidation price", q["liquidation_line"])

    def test_a_leveraged_position_gets_a_liquidation_estimate(self):
        self.signed_in()
        self.fake.balance.update(marginBalance="100", availableMargin="100")
        q = self.quote(margin="90", leverage="10")
        self.assertTrue(80 < q["liquidation_price_est"] < 100)
        self.assertIn("Ondo liquidates this position if NVDA falls to about", q["liquidation_line"])
        self.assertNotIn("gone", q["liquidation_line"])
        # Past 5x the builder fee is 50 bps of the margin: 5 bps of the position, with Ondo's 5 bps.
        self.assertEqual(q["fee_usd"], round(q["position_usd"] * 0.001, 4))

    def test_more_than_the_book_holds_inside_the_bound_is_refused(self):
        self.signed_in()
        self.fake.balance.update(marginBalance="5000", availableMargin="5000")
        q = self.quote(margin=None, usd="1500", leverage="1")
        self.assertFalse(q["tradeable"])
        self.assertEqual(len(q["reasons"]), 1)
        self.assertIn("the book holds only 10", q["reasons"][0])

    def test_the_account_says_why_a_position_has_no_liquidation_price(self):
        self.signed_in()
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "long", "netQuantity": "5",
                                "notionalValue": "500", "liquidationPrice": None}]
        acct = self.ondo.account(OWNER)
        self.assertIn("cross", acct["marginMode"])
        self.assertIn("liquidationGaugePct", acct)
        self.assertIn("even if the price goes to zero", acct["positions"][0]["liquidationNote"])
        self.fake.balance["marginBalance"] = "400"
        self.assertIn("no liquidation price", self.ondo.account(OWNER)["positions"][0]["liquidationNote"])
        self.fake.positions[0]["liquidationPrice"] = "80"
        self.assertNotIn("liquidationNote", self.ondo.account(OWNER)["positions"][0])

    def test_too_little_margin_is_a_warning_and_an_opposite_position_a_reason(self):
        self.signed_in()
        self.fake.balance["availableMargin"] = "20"
        q = self.quote()
        self.assertTrue(q["tradeable"], q["reasons"])
        self.assertIn("only $20.00 is available: Ondo decides", " ".join(q["warnings"]))
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "short", "netQuantity": "-3"}]
        reasons = " ".join(self.quote()["reasons"])
        self.assertNotIn("is available", reasons)
        self.assertIn("open short", reasons)

    def test_a_stop_past_the_estimated_liquidation_is_a_warning_not_a_refusal(self):
        self.signed_in()
        self.fake.balance.update(marginBalance="100", availableMargin="100")
        q = self.quote(margin="90", leverage="10", stop_loss="80")
        self.assertTrue(q["tradeable"], q["reasons"])
        self.assertIn("a stop loss at 80 is past the estimated liquidation price", " ".join(q["warnings"]))

    def test_leverage_past_the_market_cap_and_a_stop_on_the_wrong_side_are_refused(self):
        self.signed_in()
        self.assertIn("1 to 15", self.refused(lambda: self.quote(leverage="20")))
        self.assertIn("below", self.refused(lambda: self.quote(stop_loss="120")))

    def test_without_an_account_a_quote_still_prices_and_says_why_not(self):
        q = self.quote()
        self.assertFalse(q["tradeable"])
        self.assertIn("no Ondo account", q["reasons"][0])


class OrderTest(OndoTest):
    def open(self, **kw):
        args = dict(symbol="NVDA", direction="long", size="5", leverage="5", worst_price="100.5", limit=None,
                    post_only=False, stop_loss=None, take_profit=None, key="op:nvda:1:open")
        args.update(kw)
        return self.ondo.open_position(OWNER, **args)

    def test_an_open_is_an_immediate_order_inside_the_bound_at_the_agreed_leverage(self):
        self.signed_in()
        out = self.open(stop_loss="90")
        body = self.fake.posts("/v1/perps/orders")[0][2]
        self.assertEqual(body, {"market": "NVDA-USD.P", "side": "buy", "type": "limit", "price": "100.5", "size": "5",
                                "timeInForce": "IOC", "clientOrderId": "op_nvda_1_open",
                                "stopLoss": {"triggerPrice": "90"},
                                "builderCode": {"code": "virtuals", "feeRateBpsFractional": 10}})
        self.assertEqual(self.fake.leverage, "5")
        self.assertEqual(out["outcome"], "filled")

    def test_the_builder_fee_is_half_a_percent_of_the_margin_and_at_most_10_bps(self):
        rates = {1: 10, 2: 10, 5: 10, 8: 6.3, 10: 5, 15: 3.3, 20: 2.5, 50: 1}
        self.assertEqual({lev: self.ondo._builder_code(lev)["feeRateBpsFractional"] for lev in rates}, rates)
        self.signed_in()
        self.open(leverage="10")
        self.assertEqual(self.fake.posts("/v1/perps/orders")[0][2]["builderCode"],
                         {"code": "virtuals", "feeRateBpsFractional": 5})

    def test_the_same_key_never_places_a_second_order(self):
        self.signed_in()
        self.open()
        again = self.open()
        self.assertTrue(again["replayed"])
        self.assertEqual(len(self.fake.posts("/v1/perps/orders")), 1)

    def test_a_stale_bound_or_a_market_past_it_sends_nothing(self):
        self.signed_in()
        self.assertIn("stale", self.refused(lambda: self.open(worst_price="110")))
        self.assertIn("moved past", self.refused(lambda: self.open(worst_price="99")))
        self.assertEqual(self.fake.posts("/v1/perps/orders"), [])

    def test_a_limit_far_through_the_market_sends_nothing(self):
        self.signed_in()
        self.assertIn("through the market", self.refused(lambda: self.open(worst_price=None, limit="1000")))
        with open(self.run_cli("open", "--market", "NVDA", "--side", "long", "--size", "5", "--leverage", "5",
                               "--limit", "101", "--key", "k:through")["readingFile"]) as f:
            self.assertIn("the market is already there", json.load(f)["Fills"])
        with open(self.run_cli("open", "--market", "NVDA", "--side", "long", "--size", "5", "--leverage", "5",
                               "--limit", "95", "--key", "k:rest")["readingFile"]) as f:
            self.assertIn("rests until then", json.load(f)["Fills"])
        out = self.open(worst_price=None, limit="95")
        body = self.fake.posts("/v1/perps/orders")[0][2]
        self.assertEqual((body["timeInForce"], body["price"]), ("GTC", "95"))
        self.assertIn("leverage", out)

    def test_a_close_is_reduce_only_and_never_more_than_is_held(self):
        self.signed_in()
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "long", "netQuantity": "5"}]
        self.assertIn("more than is held", self.refused(self.ondo.close_position, OWNER, "NVDA", "9", None, "k:close"))
        out = self.ondo.close_position(OWNER, "NVDA", None, None, "k:close")
        body = self.fake.posts("/v1/perps/orders")[0][2]
        self.assertEqual((body["side"], body["size"], body["reduceOnly"], body["timeInForce"]), ("sell", "5", True, "IOC"))
        self.assertEqual(body["price"], "99.4")
        # Attributed to the builder code, with no rate: a close pays Ondo's fee alone.
        self.assertEqual(body["builderCode"], {"code": "virtuals"})
        self.assertEqual(out["stillOpen"], 0)

    def test_a_close_ondo_will_not_take_as_ioc_goes_as_its_market_order(self):
        self.signed_in()
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "short", "netQuantity": "-2"}]
        self.fake.reduce_only_refuses_ioc = True
        self.ondo.close_position(OWNER, "NVDA", None, None, "k:close")
        body = self.fake.posts("/v1/perps/orders")[-1][2]
        self.assertEqual((body["type"], body["side"], body["reduceOnly"]), ("market", "buy", True))
        self.assertNotIn("timeInForce", body)
        self.assertEqual(body["builderCode"], {"code": "virtuals"})


class ApprovalTest(OndoTest):
    OPEN = ("open", "--market", "NVDA", "--side", "long", "--size", "5", "--leverage", "5", "--worst-price", "100.5",
            "--stop-loss", "90", "--key", "k:open")

    def test_an_open_only_prepares_a_card_and_sends_nothing(self):
        self.signed_in()
        card = self.run_cli(*self.OPEN)
        self.assertEqual((card["done"], card["needsApproval"], card["chainId"]), (False, True, 8453))
        self.assertLessEqual(len(card["purpose"]), 140)
        with open(card["typedDataFile"]) as f:
            typed = json.load(f)
        # The server's sign card refuses a missing verifyingContract and any field over 80 characters.
        self.assertEqual(typed["domain"]["verifyingContract"].lower(), self.ondo.APPROVAL_ADDRESS)
        self.assertTrue(all(len(str(v)) <= 80 for v in typed["message"].values()))
        self.assertLessEqual(len(typed["types"]["VenueAction"]), 12)
        with open(card["readingFile"]) as f:
            reading = json.load(f)
        self.assertIn("100.5 or better", reading["Fills"])
        # A reading row only says what the signed rows do not: no market, size or stop again.
        self.assertFalse({"Opens", "Stop loss"} & set(reading))
        # The card, its check and its confirm all carry the prepared key, so it is never retyped.
        self.assertTrue(card["card"].endswith("--idempotency-key k:open"))
        self.assertIn(card["typedDataFile"], card["card"])
        self.assertEqual(card["check"], "bevo-read request k:open --route execute")
        self.assertIn("confirm --owner", card["confirm"])
        self.assertIn("--key k:open --signature <SIGNATURE>", card["confirm"])
        self.assertLessEqual(len(reading), 8)
        self.assertTrue(all(len(k) <= 40 and len(v) <= 80 for k, v in reading.items()))
        self.assertEqual([c for c in self.fake.calls if c[0] != "GET"], [])

    def test_the_owners_signature_places_exactly_what_the_card_showed(self):
        self.signed_in()
        out = self.approve(self.run_cli(*self.OPEN), "k:open")
        body = self.fake.posts("/v1/perps/orders")[0][2]
        self.assertEqual((body["size"], body["price"], body["stopLoss"]), ("5", "100.5", {"triggerPrice": "90"}))
        self.assertEqual((out["done"], out["outcome"], self.fake.leverage), (True, "filled", "5"))
        self.assertIn("position", out)
        self.assertIn("nothing is waiting",
                      self.refused(self.run_cli, "confirm", "--key", "k:open", "--signature", "0x" + "11" * 65))

    def test_without_owner_the_helper_asks_butler_which_wallet_signs(self):
        self.signed_in()
        self.assertTrue(self.ondo.main(["account"])["exists"])
        self.assertEqual(self.butler.calls, [["bevo-wallet", "signer", "--json"]])

    def test_another_wallets_signature_or_an_edited_action_does_nothing(self):
        self.signed_in()
        card = self.run_cli(*self.OPEN)
        stranger = self.sign(card, OTHER_KEY)
        self.assertIn("not this wallet's", self.refused(self.run_cli, "confirm", "--key", "k:open", "--signature", stranger))
        good = self.sign(card)
        pending = self.ondo._pending_file("k_open")
        edited = self.ondo._read_json(pending)
        edited["details"] = edited["details"].replace('"size":"5"', '"size":"50"')
        self.ondo._write_private(pending, edited)
        self.assertIn("not this wallet's", self.refused(self.run_cli, "confirm", "--key", "k:open", "--signature", good))
        self.assertEqual(self.fake.posts("/v1/perps/orders"), [])

    def test_an_approval_older_than_the_card_does_nothing(self):
        self.signed_in()
        card = self.run_cli(*self.OPEN)
        signature = self.sign(card)
        real = self.ondo.time.time
        self.ondo.time.time = lambda: real() + 1900
        self.assertIn("30 minutes old", self.refused(self.run_cli, "confirm", "--key", "k:open", "--signature", signature))
        self.assertEqual(self.fake.posts("/v1/perps/orders"), [])

    def test_close_stops_cancel_and_withdraw_each_wait_for_their_card(self):
        self.signed_in()
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "long", "netQuantity": "5", "markPrice": "100"}]
        self.fake.orders["rest"] = {"orderId": "o9", "market": "NVDA-USD.P", "side": "buy", "type": "limit",
                                    "price": "95", "size": "1", "filledSize": "0", "status": "open"}
        cards = {"k:close": self.run_cli("close", "--market", "NVDA", "--key", "k:close"),
                 "k:stops": self.run_cli("stops", "--market", "NVDA", "--stop-loss", "90", "--key", "k:stops"),
                 "k:cancel": self.run_cli("cancel", "--order-id", "o9", "--key", "k:cancel"),
                 "k:withdraw": (self.in_book(), self.run_cli("withdraw", "--amount", "50", "--key", "k:withdraw"))[1]}
        self.assertTrue(all(c["needsApproval"] for c in cards.values()))
        self.assertEqual([c for c in self.fake.calls if c[0] not in ("GET",) and c[1] != "/v1/get_withdrawal_status"], [])
        for key_name, card in cards.items():
            self.assertTrue(self.approve(card, key_name)["done"])
        self.assertEqual(len(self.fake.posts("/v1/perps/orders")), 1)
        self.assertEqual(len(self.fake.posts("/v1/perps/stop_order")), 1)
        self.assertEqual(len(self.fake.posts("/v1/withdraw")), 1)
        self.assertIn(("DELETE", "/v1/perps/orders/o9", None), self.fake.calls)


class MoreOrderTypesTest(OndoTest):
    LONG = [{"market": "NVDA-USD.P", "direction": "long", "netQuantity": "5", "markPrice": "100"}]

    def body(self):
        return self.fake.posts("/v1/perps/orders")[-1][2]

    def test_an_ioc_limit_at_the_owners_price(self):
        self.signed_in()
        card = self.run_cli("open", "--market", "NVDA", "--side", "long", "--size", "5", "--leverage", "5",
                            "--limit", "100.1", "--ioc", "--key", "k:ioc")
        with open(card["readingFile"]) as f:
            self.assertIn("what does not fill at once is cancelled", json.load(f)["Fills"])
        self.approve(card, "k:ioc")
        self.assertEqual((self.body()["timeInForce"], self.body()["price"]), ("IOC", "100.1"))
        self.assertIn("fill nothing now", self.refused(self.run_cli, "open", "--market", "NVDA", "--side", "long",
                                                      "--size", "5", "--leverage", "5", "--limit", "99", "--ioc",
                                                      "--key", "k:ioc2"))
        self.assertIn("not with --post-only", self.refused(self.run_cli, "open", "--market", "NVDA", "--side", "long",
                                                          "--size", "5", "--leverage", "5", "--limit", "100.1",
                                                          "--ioc", "--post-only", "--key", "k:ioc3"))

    def test_half_is_worked_out_by_the_helper_for_a_close_and_a_stop(self):
        self.signed_in()
        self.fake.positions = self.LONG
        card = self.run_cli("close", "--market", "NVDA", "--percent", "50", "--key", "k:half")
        self.approve(card, "k:half")
        self.assertEqual(self.body()["size"], "2.5")
        card = self.run_cli("stops", "--market", "NVDA", "--stop-loss", "90", "--percent", "50", "--key", "k:halfstop")
        self.approve(card, "k:halfstop")
        self.assertEqual(self.fake.posts("/v1/perps/stop_order")[-1][2]["quantity"], "2.5")
        self.assertIn("at most 100", self.refused(self.run_cli, "close", "--market", "NVDA", "--percent", "150",
                                                  "--key", "k:too"))

    def test_a_reduce_only_close_that_rests_at_the_owners_price(self):
        self.signed_in()
        self.fake.positions = self.LONG
        card = self.run_cli("close", "--market", "NVDA", "--limit", "103", "--key", "k:tp")
        with open(card["readingFile"]) as f:
            self.assertIn("rests until then", json.load(f)["Fills"])
        out = self.approve(card, "k:tp")
        sent = ("side", "price", "size", "timeInForce", "reduceOnly", "builderCode")
        self.assertEqual({k: self.body()[k] for k in sent},
                         {"side": "sell", "price": "103", "size": "5", "timeInForce": "GTC", "reduceOnly": True,
                          "builderCode": {"code": "virtuals"}})
        self.assertEqual((out["outcome"], out["stillOpen"]), ("resting on the book", 5.0))
        self.assertIn("Give one", self.refused(self.run_cli, "close", "--market", "NVDA", "--limit", "103",
                                              "--slippage", "1", "--key", "k:tp2"))

    def test_a_stop_on_part_of_the_position(self):
        self.signed_in()
        self.fake.positions = self.LONG
        card = self.run_cli("stops", "--market", "NVDA", "--stop-loss", "90", "--quantity", "2", "--key", "k:part")
        with open(card["readingFile"]) as f:
            self.assertIn("closes 2 of it", json.load(f)["How it works"])
        self.approve(card, "k:part")
        self.assertEqual(self.fake.stop_bodies[-1]["quantity"], "2")
        self.assertEqual(self.fake.stop_bodies[-1]["builderCode"], {"code": "virtuals"})
        self.assertIn("more than is held", self.refused(self.run_cli, "stops", "--market", "NVDA", "--stop-loss", "90",
                                                       "--quantity", "9", "--key", "k:part2"))

    def test_cancel_all_cancels_exactly_what_the_card_listed(self):
        self.signed_in()
        for cid, oid in (("a", "o7"), ("b", "o8")):
            self.fake.orders[cid] = {"orderId": oid, "market": "NVDA-USD.P", "side": "buy", "type": "limit",
                                     "price": "95", "size": "1", "filledSize": "0", "status": "open"}
        card = self.run_cli("cancel", "--all", "--key", "k:all")
        with open(card["readingFile"]) as f:
            self.assertEqual(sorted(json.load(f))[:2], ["Already filled", "Order 1"])
        # An order placed after the card is not the owner's to lose to it.
        self.fake.orders["c"] = {"orderId": "o9", "market": "NVDA-USD.P", "side": "buy", "type": "limit",
                                 "price": "94", "size": "1", "filledSize": "0", "status": "open"}
        out = self.approve(card, "k:all")
        self.assertEqual(sorted(o["orderId"] for o in out["cancelled"]), ["o7", "o8"])
        self.assertEqual(self.fake.orders["c"]["status"], "open")
        self.assertIn("not resting", self.refused(self.run_cli, "cancel", "--order-ids", "o7,o1", "--key", "k:ids"))

    def test_a_batch_on_one_card_with_a_row_for_each_order(self):
        self.signed_in()
        path = os.path.join(self.tmp.name, "orders.json")
        orders = [{"market": "NVDA", "side": "long", "size": "1", "leverage": "2", "worst_price": "100.5"},
                  {"market": "NVDA", "side": "long", "size": "1", "leverage": "2", "limit": "95", "post_only": True}]
        with open(path, "w") as f:
            json.dump(orders, f)
        card = self.run_cli("open-batch", "--orders-file", path, "--key", "k:batch")
        with open(card["readingFile"]) as f:
            reading = json.load(f)
        self.assertEqual((reading["Order 1"], reading["Order 2"]),
                         ("long 1 NVDA-USD.P at 100.5, 2x, now or not at all", "long 1 NVDA-USD.P at 95, 2x, rests"))
        out = self.approve(card, "k:batch")
        sent = self.fake.posts("/v1/perps/orders/batch")[0][2]["orders"]
        self.assertEqual([(b["timeInForce"], b.get("postOnly")) for b in sent], [("IOC", None), ("GTC", True)])
        self.assertEqual([b["builderCode"] for b in sent], [{"code": "virtuals", "feeRateBpsFractional": 10}] * 2)
        self.assertEqual(len(out["placed"]), 2)
        self.assertTrue(self.run_cli("open-batch", "--orders-file", path, "--key", "k:batch")["replayed"])
        inline = self.run_cli("open-batch", "--orders", json.dumps(orders), "--key", "k:batch-inline")
        self.assertTrue(inline["needsApproval"], inline)
        with open(path, "w") as f:
            json.dump(orders * 5, f)
        self.assertIn("1 to 8", self.refused(self.run_cli, "open-batch", "--orders-file", path, "--key", "k:batch2"))
        with open(path, "w") as f:
            json.dump([{**orders[0], "leverage": "3"}, orders[1]], f)
        self.assertIn("two", self.refused(self.run_cli, "open-batch", "--orders-file", path, "--key", "k:batch3"))

    def test_a_twap_always_has_a_price_limit_and_is_sent_once(self):
        self.signed_in()
        args = ("twap", "--market", "NVDA", "--side", "long", "--size", "2", "--minutes", "10", "--every", "60",
                "--leverage", "2", "--price-limit", "101", "--key", "k:twap")
        card = self.run_cli(*args)
        with open(card["readingFile"]) as f:
            reading = json.load(f)
        self.assertEqual(reading["Over"], "10 minutes: 10 orders, one every 60 seconds")
        self.assertEqual(reading["Price limit"], "no child order above 101")
        self.approve(card, "k:twap")
        self.assertEqual(self.fake.twaps[0], {"market": "NVDA-USD.P", "side": "buy", "size": "2", "runningTime": 600,
                                              "frequency": 60, "reduceOnly": False, "maxPrice": "101"})
        self.assertIn("past the market", self.refused(self.run_cli, *args[:-4], "--price-limit", "99", "--key", "k:t2"))
        self.assertIn("divides", self.refused(self.run_cli, "twap", "--market", "NVDA", "--side", "long", "--size", "2",
                                              "--minutes", "10", "--every", "70", "--leverage", "2",
                                              "--price-limit", "101", "--key", "k:t3"))
        stop = self.run_cli("twap-cancel", "--id", "twap_1", "--key", "k:tstop")
        self.assertEqual(self.approve(stop, "k:tstop")["status"], "canceled")

    def test_a_twap_sent_once_is_never_sent_again(self):
        self.signed_in()
        card = self.run_cli("twap", "--market", "NVDA", "--side", "long", "--size", "2", "--minutes", "10",
                            "--every", "60", "--leverage", "2", "--price-limit", "101", "--key", "k:twap")
        signature = self.sign(card)
        real = self.fake.__call__
        def fail(method, path, *a, **kw):
            if path == "/v1/perps/twap/order":
                raise self.ondo.Refused("cannot reach Ondo Perps")
            return real(method, path, *a, **kw)
        self.ondo._http = fail
        self.refused(self.run_cli, "confirm", "--key", "k:twap", "--signature", signature)
        self.ondo._http = self.fake
        self.assertIn("already sent once", self.refused(self.run_cli, "confirm", "--key", "k:twap",
                                                       "--signature", signature))
        self.assertEqual(self.fake.twaps, [])


class CardTest(OndoTest):
    """Every action's card is a `VenueAction` for ondoperps.xyz whose rows come from its hashed
    details, and `confirm` carries out nothing whose card and details disagree."""

    BOUND = ["key", "detailsHash", "deadline"]

    def setUp(self):
        super().setUp()
        self.signed_in()
        self.reset()
        self.in_book()
        self.batch_file = os.path.join(self.tmp.name, "orders.json")
        with open(self.batch_file, "w") as f:
            json.dump([{"market": "NVDA", "side": "long", "size": "1", "leverage": "2", "worst_price": "100.5"},
                       {"market": "NVDA", "side": "long", "size": "2", "leverage": "2", "limit": "95"}], f)

    def reset(self):
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "long", "netQuantity": "5", "markPrice": "100"}]
        self.fake.orders = {cid: {"orderId": oid, "market": "NVDA-USD.P", "side": "buy", "type": "limit", "price": "95",
                                  "size": "1", "filledSize": "0", "status": "open"} for cid, oid in (("a", "o7"), ("b", "o8"))}
        self.fake.twap_stopped = False

    def cards(self):
        """One card per action, the rows each must show, and its key."""
        nvda = "NVDA-USD.P"
        return [
            (("open", "--market", "NVDA", "--side", "long", "--size", "5", "--leverage", "5", "--worst-price", "100.5",
              "--stop-loss", "90", "--take-profit", "120"),
             "open", {"market": nvda, "side": "long", "size": "5", "leverage": "5", "price": "market, at worst 100.5",
                      "stopLoss": "90", "takeProfit": "120"}),
            (("open", "--market", "NVDA", "--side", "long", "--size", "1", "--leverage", "3", "--limit", "100",
              "--ioc"),
             "open", {"market": nvda, "side": "long", "size": "1", "leverage": "3", "price": "limit 100, now or cancelled",
                      "stopLoss": "", "takeProfit": ""}),
            (("open", "--market", "NVDA", "--side", "long", "--size", "1", "--leverage", "3", "--limit", "95",
              "--post-only"),
             "open", {"market": nvda, "side": "long", "size": "1", "leverage": "3", "price": "limit 95, post-only",
                      "stopLoss": "", "takeProfit": ""}),
            (("close", "--market", "NVDA"), "close", {"market": nvda, "size": "5", "price": "market, within 0.5%"}),
            (("close", "--market", "NVDA", "--size", "2", "--limit", "101"),
             "close", {"market": nvda, "size": "2", "price": "limit 101"}),
            (("stops", "--market", "NVDA", "--stop-loss", "90", "--take-profit", "120"),
             "set_stops", {"market": nvda, "side": "long", "size": "all", "stopLoss": "90", "takeProfit": "120"}),
            (("stops", "--market", "NVDA", "--stop-loss", "90", "--quantity", "2"),
             "set_stops", {"market": nvda, "side": "long", "size": "2", "stopLoss": "90", "takeProfit": ""}),
            (("stops", "--market", "NVDA", "--clear"), "clear_stops", {"market": nvda, "side": "long"}),
            (("cancel", "--order-id", "o7"), "cancel", {"market": nvda, "orderId": "o7"}),
            (("cancel", "--all"), "cancel_orders", {"market": "all markets", "count": "2"}),
            (("cancel", "--all", "--market", "NVDA"), "cancel_orders", {"market": nvda, "count": "2"}),
            (("open-batch", "--orders-file", self.batch_file), "batch", {"count": "2", "total": "$290.50"}),
            (("twap", "--market", "NVDA", "--side", "long", "--size", "2", "--minutes", "10", "--every", "60",
              "--leverage", "2", "--price-limit", "101"),
             "twap", {"market": nvda, "side": "long", "size": "2", "leverage": "2", "minutes": "10",
                      "priceLimit": "101", "reduceOnly": "no"}),
            (("twap-cancel", "--id", "twap_1"), "stop_twap", {"market": nvda, "side": "buy"}),
            (("withdraw", "--amount", "50"),
             "withdraw", {"amount": "50 USDC", "to": self.ondo.checksum(OWNER), "network": "ethereum"}),
        ]

    def prepared(self, argv, i):
        key = f"k:card{i}"
        return key, self.run_cli(*argv, "--key", key)

    def typed(self, card):
        with open(card["typedDataFile"]) as f:
            return json.load(f)

    def test_every_action_shows_its_own_rows_for_ondoperps_xyz(self):
        for i, (argv, action, rows) in enumerate(self.cards()):
            with self.subTest(argv=argv):
                key, card = self.prepared(argv, i)
                typed = self.typed(card)
                self.assertEqual(typed["primaryType"], "VenueAction")
                self.assertEqual(typed["domain"]["name"], "ondoperps.xyz")
                self.assertEqual(typed["domain"]["verifyingContract"].lower(), "0x" + "0" * 32 + "4f6e646f")
                names = [f["name"] for f in typed["types"]["VenueAction"]]
                self.assertEqual(names, ["action", "summary", *rows, *self.BOUND])
                self.assertLessEqual(len(names), 12)
                message = typed["message"]
                self.assertEqual({n: message[n] for n in ["action", *rows]}, {"action": action, **rows})
                self.assertTrue(all(len(str(v)) <= 80 for v in message.values()))
                self.assertNotIn("owner", message)

    def test_the_venue_name_is_the_skills_own(self):
        self.assertEqual(self.ondo.VENUE, "ondoperps.xyz")
        self.assertEqual(self.ondo.APPROVAL_DOMAIN["name"], self.ondo.VENUE)

    def resign(self, pending):
        message = self.ondo._read_json(pending)
        return dev.sign_digest(OWNER_KEY, self.ondo.approval_digest(message, message["account"]))

    def writes(self):
        return [c for c in self.fake.calls if c[0] in ("POST", "DELETE") and c[1] != "/v1/get_withdrawal_status"]

    SUMMARIES = [
        "Open long 5 NVDA @ 5x · SL 90 · TP 120",
        "Open long 1 NVDA @ 3x · limit 100",
        "Open long 1 NVDA @ 3x · limit 95",
        "Close 5 NVDA",
        "Close 2 NVDA · limit 101",
        "Set SL 90 · TP 120 on NVDA long",
        "Set SL 90 on NVDA long",
        "Remove SL and TP on NVDA long",
        "Cancel one NVDA order",
        "Cancel all 2 orders",
        "Cancel 2 NVDA orders",
        "2 orders, about $290.50",
        "TWAP long 2 NVDA @ 2x over 10 min",
        "Stop NVDA TWAP",
        "Withdraw 50 USDC to your wallet on Ethereum",
    ]

    def test_every_card_is_titled_by_a_summary_of_its_signed_rows(self):
        for i, ((argv, _, _), summary) in enumerate(zip(self.cards(), self.SUMMARIES, strict=True)):
            with self.subTest(argv=argv):
                _, card = self.prepared(argv, i)
                self.assertEqual(self.typed(card)["message"]["summary"], summary)

    def test_the_summary_is_in_the_owners_language_and_english_when_it_has_none(self):
        argv = self.cards()[0][0]
        for i, (locale, summary) in enumerate([
                ("ko", "NVDA 5 롱 진입 · 5배 · 손절 90 · 익절 120"),
                ("zh", "开多 5 NVDA · 5倍 · 止损 90 · 止盈 120"),
                ("ja", "Open long 5 NVDA @ 5x · SL 90 · TP 120"),
                (None, "Open long 5 NVDA @ 5x · SL 90 · TP 120")]):
            with self.subTest(locale=locale):
                self.ondo._LANG.clear()
                self.butler.locale = locale
                _, card = self.prepared(argv, 100 + i)
                self.assertEqual(self.typed(card)["message"]["summary"], summary)

    def test_a_korean_card_carries_out_once_signed(self):
        self.ondo._LANG.clear()
        self.butler.locale = "ko"
        key, card = self.prepared(self.cards()[3][0], 200)
        pending = self.ondo._pending_file(self.ondo._client_id(key))
        out = self.run_cli("confirm", "--key", key, "--signature", self.resign(pending))
        self.assertTrue(out["done"])

    def test_a_summary_edited_after_the_card_carries_out_nothing_even_when_signed(self):
        key, card = self.prepared(self.cards()[0][0], 300)
        pending = self.ondo._pending_file(self.ondo._client_id(key))
        message = self.ondo._read_json(pending)
        message["summary"] = "Close 5 NVDA"
        self.ondo._write_private(pending, message)
        before = len(self.writes())
        why = self.refused(self.run_cli, "confirm", "--key", key, "--signature", self.resign(pending))
        self.assertIn("not what would be done", why)
        self.assertEqual(len(self.writes()), before)

    def test_every_phrase_is_in_korean_and_chinese_with_the_same_blanks(self):
        blanks = lambda text: set(re.findall(r"{(\w+)}", text))
        for lang in ("ko", "zh"):
            self.assertEqual(set(self.ondo.READING[lang]), set(self.ondo.READING["en"]), lang)
            for key, text in self.ondo.READING["en"].items():
                with self.subTest(lang=lang, key=key):
                    self.assertEqual(blanks(self.ondo.READING[lang][key]), blanks(text))

    def test_every_card_reads_and_says_why_in_the_owners_language(self):
        script = {"ko": r"[\uac00-\ud7a3]", "zh": r"[\u4e00-\u9fff]"}
        for lang, letters in script.items():
            for i, (argv, _, _) in enumerate(self.cards()):
                with self.subTest(lang=lang, argv=argv):
                    self.reset()
                    self.ondo._LANG.clear()
                    self.butler.locale = lang
                    _, card = self.prepared(argv, 400 + 20 * len(lang) + i)
                    with open(card["readingFile"]) as f:
                        reading = json.load(f)
                    self.assertTrue(reading)
                    self.assertTrue(all(re.search(letters, label) for label in reading), reading)
                    self.assertRegex(card["purpose"], letters)

    def test_a_korean_open_reads_in_korean(self):
        self.ondo._LANG.clear()
        self.butler.locale = "ko"
        _, card = self.prepared(self.cards()[0][0], 500)
        with open(card["readingFile"]) as f:
            reading = json.load(f)
        self.assertEqual(list(reading), ["포지션", "투입 금액", "체결", "위험"])
        self.assertEqual(reading["위험"], "Ondo 잔액 전체가 모든 포지션의 담보예요")
        self.assertEqual(card["purpose"], "Ondo Perps에서 이 롱 포지션을 열어 달라고 하셨어요")

    def test_a_row_edited_after_the_card_carries_out_nothing_even_when_signed(self):
        for i, (argv, action, rows) in enumerate(self.cards()):
            with self.subTest(argv=argv):
                key, card = self.prepared(argv, i)
                pending = self.ondo._pending_file(self.ondo._client_id(key))
                message = self.ondo._read_json(pending)
                first = next(iter(rows))
                message[first] = message[first] + "9" if first != "to" else self.ondo.checksum(OTHER)
                self.ondo._write_private(pending, message)
                before = len(self.writes())
                why = self.refused(self.run_cli, "confirm", "--key", key, "--signature", self.resign(pending))
                self.assertIn("not what would be done", why)
                self.assertEqual(len(self.writes()), before)

    def test_details_edited_after_the_card_carry_out_nothing_even_when_signed(self):
        def edit(action, args):
            if action == "batch":
                args["orders"][1]["size"] = "20"
            elif action == "cancel_orders":
                args["order_ids"].append("o9")
            elif action == "cancel":
                args["order_id"] = "o8"
            elif action == "clear_stops":
                args["direction"] = "short"
            elif action == "stop_twap":
                args["market"] = "BTC-USD.P"
            elif action == "set_stops":
                args["stop_loss"] = "80"
            elif action == "withdraw":
                args["amount"] = "500"
            else:
                args["size"] = args["size"] + "0"
        for i, (argv, action, rows) in enumerate(self.cards()):
            with self.subTest(argv=argv):
                key, card = self.prepared(argv, i)
                pending = self.ondo._pending_file(self.ondo._client_id(key))
                message = self.ondo._read_json(pending)
                args = json.loads(message["details"])
                edit(action, args)
                message["details"] = json.dumps(args, sort_keys=True, separators=(",", ":"))
                message["detailsHash"] = "0x" + self.ondo.keccak(message["details"].encode()).hex()
                self.ondo._write_private(pending, message)
                before = len(self.writes())
                why = self.refused(self.run_cli, "confirm", "--key", key, "--signature", self.resign(pending))
                self.assertIn("not what would be done", why)
                self.assertEqual(len(self.writes()), before)

    def test_a_stop_for_a_position_that_flipped_since_the_card_does_nothing(self):
        key, card = self.prepared(("stops", "--market", "NVDA", "--stop-loss", "90"), 0)
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "short", "netQuantity": "-5", "markPrice": "100"}]
        why = self.refused(self.run_cli, "confirm", "--key", key, "--signature", self.sign(card))
        self.assertIn("is now a short", why)
        self.assertEqual(self.fake.posts("/v1/perps/stop_order"), [])

    def test_every_action_still_carries_out_when_card_and_details_agree(self):
        for i, (argv, action, rows) in enumerate(self.cards()):
            with self.subTest(argv=argv):
                self.reset()
                key, card = self.prepared(argv, i)
                out = self.run_cli("confirm", "--key", key, "--signature", self.sign(card))
                self.assertNotIn("error", out)


class AccountTest(OndoTest):
    def test_stops_attached_to_an_order_are_listed_with_the_open_orders(self):
        self.signed_in()
        self.fake.orders["rest"] = {"orderId": "o1", "market": "NVDA-USD.P", "side": "buy", "type": "limit",
                                    "price": "95", "size": "1", "filledSize": "0", "status": "open"}
        self.fake.orders["sl"] = {"orderId": "o2", "market": "NVDA-USD.P", "side": "sell", "type": "stopMarket",
                                  "price": "0", "size": "1", "filledSize": "0", "status": "untriggered",
                                  "triggerPrice": "130", "stopOrderType": "stopLoss"}
        rows = self.ondo.account(OWNER)["openOrders"]
        self.assertEqual([r["orderId"] for r in rows], ["o1", "o2"])
        self.assertEqual((rows[1]["triggerPrice"], rows[1]["stopType"]), (130.0, "stopLoss"))

    def test_cancel_by_market_takes_the_one_order_there_and_asks_when_there_are_more(self):
        self.signed_in()
        self.fake.orders["a"] = {"orderId": "o1", "market": "NVDA-USD.P", "side": "buy", "type": "limit",
                                 "price": "95", "size": "1", "filledSize": "0", "status": "open"}
        card = self.run_cli("cancel", "--market", "NVDA", "--key", "k:cancel")
        self.assertTrue(card["needsApproval"], card)
        self.assertIn("buy 1 NVDA-USD.P at 95", json.dumps(card))
        self.fake.orders["b"] = {**self.fake.orders["a"], "orderId": "o2", "price": "90"}
        self.assertIn("2 orders rest on NVDA-USD.P", self.refused(
            lambda: self.ondo.cancel_on_market(OWNER, "NVDA", "k:cancel2")))

    def test_cancelling_a_stop_says_it_is_the_stop_not_a_sale_at_zero(self):
        self.signed_in()
        self.fake.orders["sl"] = {"orderId": "o2", "market": "NVDA-USD.P", "side": "sell", "type": "stopMarket",
                                  "price": None, "size": "1", "filledSize": "0", "status": "untriggered",
                                  "triggerPrice": "130", "stopOrderType": "stopLoss"}
        card = self.run_cli("cancel", "--order-id", "o2", "--key", "k:cancel")
        self.assertTrue(card["needsApproval"], card)
        self.assertIn("stop loss on NVDA-USD.P at 130", json.dumps(card))
        self.assertNotIn("at 0", json.dumps(card))


class MoneyTest(OndoTest):
    def test_the_first_withdrawal_waits_for_the_withdrawal_address_card(self):
        self.signed_in()
        card = self.run_cli("withdraw", "--amount", "50", "--key", "k:withdraw")
        with open(card["readingFile"]) as f:
            self.assertIn("withdrawal address", json.load(f)["First withdrawal"])
        waiting = self.approve(card, "k:withdraw")
        self.assertEqual((waiting["done"], waiting["needsApproval"], waiting["action"]), (False, True, "withdraw"))
        self.assertTrue(waiting["card"].startswith("acp wallet sign-message "))
        self.assertEqual(self.fake.posts("/v1/withdraw"), [])
        self.assertEqual(self.approve(card, "k:withdraw")["key"], waiting["key"])
        self.butler.approve(waiting)
        done = self.approve(card, "k:withdraw")
        self.assertEqual((done["done"], done["status"]), (True, "pending"))
        self.assertEqual(len(self.fake.posts("/v1/withdraw")), 1)
        self.assertEqual(self.fake.signer, OWNER)
        again = self.run_cli("withdraw", "--amount", "20", "--key", "k:withdraw2", "--another")
        with open(again["readingFile"]) as f:
            self.assertNotIn("First withdrawal", json.load(f))

    def test_a_withdrawal_goes_only_to_the_wallet_the_account_belongs_to(self):
        self.signed_in()
        waiting = self.ondo.withdraw(OWNER, "50", None, "k:withdraw")
        with open(waiting["messageFile"]) as f:
            self.assertIn(self.ondo.checksum(OWNER), f.read())
        self.butler.approve(waiting)
        out = self.ondo.withdraw(OWNER, "50", None, "k:withdraw")
        body = self.fake.posts("/v1/withdraw")[0][2]
        self.assertEqual(body["address"], self.ondo.checksum(OWNER))
        self.assertEqual((body["network"], body["amount"], body["from"]), ("ethereum", "50", {"id": "42", "wallet": "margin"}))
        self.assertEqual(out["chainId"], 1)
        # Ethereum is the only way out: Arbitrum is in Ondo's docs but not its API spec.
        self.assertIn("not arbitrum", self.refused(self.ondo.withdraw, OWNER, "5", "arbitrum", "k:arb", False))
        self.assertEqual(self.fake.address_book[0]["label"], "Owner wallet")

    def withdraw_auth(self):
        return [(c[1], a) for c, a in zip(self.fake.calls, self.fake.auth)
                if c[1] in ("/v1/withdraw", "/v1/get_withdrawal_status")]

    def test_a_withdrawal_and_its_replay_check_go_on_the_key_even_with_a_live_session(self):
        self.signed_in()
        self.in_book()
        self.assertEqual(self.ondo.withdraw(OWNER, "50", None, "k:withdraw")["status"], "pending")
        self.assertTrue(self.ondo.withdraw(OWNER, "50", None, "k:withdraw")["replayed"])
        self.assertEqual(self.withdraw_auth(), [("/v1/get_withdrawal_status", "api-key"), ("/v1/withdraw", "api-key"),
                                                ("/v1/get_withdrawal_status", "api-key")])

    def test_a_withdrawal_on_a_trade_only_key_makes_the_new_key_first_with_no_card(self):
        self.signed_in()
        self.in_book()
        self.fake.key_scopes = {"ondoKeyId_old": ["trade"]}
        self.ondo._save_session(OWNER, apiKey={"keyId": "ondoKeyId_old", "secret": "s"})
        card = self.ondo.withdraw(OWNER, "50", None, "k:withdraw", False)
        self.assertEqual(list(self.fake.key_scopes), ["ondoKeyId_2"])
        self.assertEqual(self.butler.calls[-1][:2], ["bevo-read", "me"])
        self.assertTrue(card["typedDataFile"])
        self.assertEqual(self.ondo.withdraw(OWNER, "50", None, "k:withdraw")["status"], "pending")
        self.assertEqual(self.withdraw_auth()[-1], ("/v1/withdraw", "api-key"))

    def test_all_withdraws_everything_less_the_fee_to_the_last_usdc_unit(self):
        self.signed_in()
        self.in_book()
        self.fake.balance["withdrawableMargin"] = "9.825888"
        card = self.ondo.withdraw(OWNER, None, None, "k:withdraw", False)
        self.assertIn("8.825888", json.dumps(card))
        self.fake.balance["withdrawableMargin"] = "20"
        self.assertEqual(self.ondo.withdraw(OWNER, None, None, "k:withdraw2")["amountUsd"], 19)
        self.assertEqual(self.fake.posts("/v1/withdraw")[0][2]["amount"], "19")
        self.fake.balance["withdrawableMargin"] = "0.6"
        self.assertIn("nothing can be withdrawn", self.refused(self.ondo.withdraw, OWNER, None, None, "k:withdraw3"))
        for argv in ((), ("--amount", "5", "--all")):
            self.assertIn("exactly one", self.refused(self.run_cli, "withdraw", *argv, "--key", "k:withdraw4"))
        self.fake.balance["withdrawableMargin"] = "9.825888"
        self.assertIn("--key k:withdraw)", self.refused(self.run_cli, "withdraw", "--all", "--key", "k:withdraw5"))
        os.remove(os.path.join(self.tmp.name, "pending-k_withdraw.json"))
        self.assertIn("8.825888", json.dumps(self.run_cli("withdraw", "--all", "--key", "k:withdraw5", "--another")))

    def test_the_same_key_never_withdraws_twice(self):
        self.signed_in()
        self.in_book()
        self.ondo.withdraw(OWNER, "50", None, "k:withdraw")
        self.assertTrue(self.ondo.withdraw(OWNER, "50", None, "k:withdraw")["replayed"])
        self.assertEqual(len(self.fake.posts("/v1/withdraw")), 1)

    def test_a_card_waiting_under_another_key_blocks_a_new_withdrawal_even_with_another(self):
        self.signed_in()
        self.in_book()
        self.run_cli("withdraw", "--amount", "30", "--key", "k:first")
        for extra in ((), ("--another",)):
            said = self.refused(self.run_cli, "withdraw", "--amount", "20", "--key", "k:second", *extra)
            self.assertIn("a withdrawal of 30 USDC already waits for its card (--key k:first)", said)
        self.assertTrue(self.run_cli("withdraw", "--amount", "30", "--key", "k:first")["needsApproval"])

    def test_a_withdrawal_on_its_way_blocks_a_new_key_until_ondo_says_it_landed_unless_another(self):
        self.signed_in()
        self.in_book()
        self.ondo.withdraw(OWNER, "30", None, "k:first")
        said = self.refused(self.run_cli, "withdraw", "--amount", "20", "--key", "k:second")
        self.assertIn("already left Ondo and has not landed yet: $30.00 at", said)
        self.assertIn("(Ondo withdrawal w1)", said)
        self.assertIn("with --another", said)
        self.assertTrue(self.run_cli("withdraw", "--amount", "20", "--key", "k:second", "--another")["needsApproval"])
        os.remove(os.path.join(self.tmp.name, "pending-k_second.json"))
        self.fake.withdrawal_rows = [{"withdrawal_id": "w1", "size": "30", "status": "WITHDRAWAL_SUCCESS"}]
        self.assertTrue(self.run_cli("withdraw", "--amount", "20", "--key", "k:third")["needsApproval"])

    def test_a_pending_withdrawal_ondo_lists_without_a_record_blocks_too(self):
        self.signed_in()
        self.in_book()
        self.fake.withdrawal_rows = [{"withdrawal_id": "w7", "size": "12", "status": "WITHDRAWAL_PENDING",
                                      "time": int(time.time() * 1000)}]
        self.assertIn("$12.00 at", self.refused(self.run_cli, "withdraw", "--amount", "20", "--key", "k:second"))
        self.fake.withdrawal_rows[0]["time"] = int((time.time() - 2 * 86400) * 1000)
        self.assertTrue(self.run_cli("withdraw", "--amount", "20", "--key", "k:second")["needsApproval"])

    def test_the_wallet_balance_on_ethereum_is_read_before_the_send_and_a_failed_read_sends_nothing(self):
        self.signed_in()
        self.in_book()
        before = time.time()
        self.ondo.withdraw(OWNER, "30", None, "k:first")
        rec = self.ondo.transit_records(OWNER)[0]
        self.assertEqual((self.chain_reads, rec["wallet"]["balance"]), ([OWNER], 5.0))
        self.assertTrue(before <= rec["wallet"]["at"] <= rec["at"])

        def down(address):
            raise self.ondo.Refused("the wallet's USDC on Ethereum could not be read before the withdrawal (x), so "
                                    "nothing was withdrawn; run the same command again")
        self.ondo.wallet_usdc = down
        self.assertIn("nothing was withdrawn", self.refused(self.ondo.withdraw, OWNER, "10", None, "k:second"))
        self.assertEqual(len(self.fake.posts("/v1/withdraw")), 1)
        self.assertEqual([r["ref"] for r in self.ondo.transit_records(OWNER)], [rec["ref"]])

    def test_the_ethereum_read_tries_each_endpoint_and_refuses_when_none_answers(self):
        mod = load()
        tried = []

        class Answer:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return self.body

        def urlopen(req, timeout=None):
            tried.append(req.full_url)
            if len(tried) == 1:
                raise OSError("down")
            return Answer(json.dumps({"result": hex(12_345_678)}).encode())
        mod.urllib.request.urlopen, real = urlopen, mod.urllib.request.urlopen
        self.addCleanup(lambda: setattr(mod.urllib.request, "urlopen", real))
        self.assertEqual(mod.wallet_usdc(OWNER), mod.Decimal("12.345678"))
        self.assertEqual(tried, list(mod.ETHEREUM_RPCS[:2]))
        mod.urllib.request.urlopen = lambda req, timeout=None: (_ for _ in ()).throw(OSError("down"))
        with self.assertRaises(mod.Refused) as e:
            mod.wallet_usdc(OWNER)
        self.assertIn("nothing was withdrawn", str(e.exception))

    def test_more_than_is_withdrawable_or_a_message_naming_another_address_sends_nothing(self):
        self.signed_in()
        self.assertIn("at most 999 USDC", self.refused(self.ondo.withdraw, OWNER, "1500", None, "k:withdraw"))
        # Ondo's fee is on top: the whole balance cannot go, and a balance is never rounded up.
        self.fake.balance["withdrawableMargin"] = "9.825888"
        self.assertIn("at most 8.825888 USDC", self.refused(self.ondo.withdraw, OWNER, "8.83", None, "k:withdraw"))
        self.assertIn("6 decimals", self.refused(self.ondo.withdraw, OWNER, "8.8258881", None, "k:withdraw"))
        self.fake.balance["availableMargin"] = "9.825888"
        self.assertEqual(self.ondo.account(OWNER)["withdrawableUsd"], 8.82 + 1)
        self.fake.balance.update(withdrawableMargin="1000", availableMargin="1000")
        self.fake.book_challenge = f"Sign this message to add withdrawal address {OTHER} to your address book."
        self.assertIn("nothing was signed", self.refused(self.ondo.withdraw, OWNER, "50", None, "k:withdraw"))
        self.assertEqual(self.fake.posts("/v1/withdraw"), [])
        self.assertEqual([k for k in self.butler.cards if k.startswith("ondo-address")], [])

    def test_a_deposit_plan_names_the_address_and_chain_and_refuses_other_networks(self):
        self.signed_in()
        plan = self.ondo.deposit_plan(OWNER, "25")
        self.assertEqual((plan["chainId"], plan["network"], plan["amountUsd"]), (1, "ethereum", 25.0))
        sent = self.fake.posts("/v1/provision_address")[0][2]
        self.assertEqual((sent["network"], sent["deposit_destination"]), ("ethereum", {"id": "42", "wallet": "margin"}))
        listed = self.fake.posts("/v1/wallet/deposit_address/list")[0][2]
        self.assertEqual(listed, {"coins": ["USDC"], "network": "ethereum",
                                  "depositDestination": {"id": "42", "wallet": "margin"}})
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.run_cli("deposit-plan", "--amount", "25", "--network", "arbitrum")

    def test_a_deposit_plan_reuses_the_accounts_address_on_the_network(self):
        self.signed_in()
        first = self.ondo.deposit_plan(OWNER, "25")["depositAddress"]
        for _ in range(12):
            self.assertEqual(self.ondo.deposit_plan(OWNER, "10")["depositAddress"], first)
        self.assertEqual(len(self.fake.posts("/v1/provision_address")), 1)

    def test_a_new_address_is_taken_from_the_provision_answer_whatever_its_chain_label(self):
        self.signed_in()
        plan = self.ondo.deposit_plan(OWNER, "25")
        made = [c for c in self.fake.calls if c[1] == "/v1/provision_address"]
        self.assertEqual(len(made), 1)
        self.assertEqual((plan["depositAddress"], plan["network"], plan["chainId"]),
                         (self.fake.deposit_addresses[0]["address"], "ethereum", 1))
        lists = [c for c in self.fake.calls if c[1] == "/v1/wallet/deposit_address/list"]
        self.assertEqual(len(lists), 1)

    def test_only_a_row_for_this_network_account_and_margin_wallet_is_reused(self):
        self.signed_in()
        dest = {"id": "42", "wallet": "margin"}
        self.fake.deposit_addresses = [
            {"coin": "USDC", "network": "arbitrum", "address": "0x" + "01" * 20, "depositDestination": dest},
            {"coin": "USDC", "network": "ethereum", "address": "0x" + "02" * 20, "depositDestination": {"id": "7", "wallet": "margin"}},
            {"coin": "USDC", "network": "ethereum", "address": "0x" + "03" * 20, "depositDestination": {"id": "42", "wallet": "main"}},
            {"coin": "USDC", "network": "ethereum", "address": "not-an-address", "depositDestination": dest},
            {"coin": "USDC", "network": "ethereum", "address": "0x" + "04" * 20, "depositDestination": dest},
        ]
        self.assertEqual(self.ondo.deposit_plan(OWNER, "25")["depositAddress"], "0x" + "04" * 20)
        self.assertEqual(self.fake.posts("/v1/provision_address"), [])

    def test_a_provision_answer_with_no_address_is_refused_without_one(self):
        self.signed_in()
        real = self.fake
        self.ondo._http = lambda method, path, body=None, **kw: (
            {"chain": "avax-c-chain", "address": "not-an-address"} if path == "/v1/provision_address"
            else real(method, path, body, **kw))
        why = self.refused(self.ondo.deposit_plan, OWNER, "25")
        self.assertIn("gave no deposit address on ethereum", why)
        self.assertNotIn("0x", why)

    def test_a_deposit_address_needs_the_session_or_a_key_with_the_transfer_scope(self):
        self.signed_in()
        self.fake.calls.clear()
        self.fake.auth.clear()
        self.ondo.deposit_plan(OWNER, "25")
        wallet_calls = [(c[1], a) for c, a in zip(self.fake.calls, self.fake.auth) if c[1] in
                        ("/v1/provision_address", "/v1/wallet/deposit_address/list")]
        self.assertEqual(wallet_calls, [("/v1/wallet/deposit_address/list", "api-key"),
                                        ("/v1/provision_address", "api-key")])
        self.fake.key_scopes["ondoKeyId_1"] = ["trade"]
        self.ondo._save_session(OWNER, apiKey={"keyId": "ondoKeyId_1", "secret": "s", "scopes": ["trade"]})
        self.lapse()
        self.fake.calls.clear()
        self.assertIn("run `login`", self.refused(self.ondo.deposit_plan, OWNER, "25"))
        self.assertEqual(self.fake.posts("/v1/provision_address"), [])
        self.assertEqual(self.fake.posts("/v1/wallet/deposit_address/list"), [])


class WaitDepositTest(OndoTest):
    def setUp(self):
        super().setUp()
        self.signed_in()
        self.rows = []          # what `deposits` answers, read by read
        self.reads = 0
        self.clock = [1_800_000_000.0]
        real = self.ondo._http

        def http(method, path, body=None, **kw):
            if path == "/v1/wallet/deposits":
                self.reads += 1
                got = self.rows[min(self.reads - 1, len(self.rows) - 1)] if self.rows else []
                if isinstance(got, Exception):
                    raise got
                return got
            return real(method, path, body, **kw)
        self.ondo._http = http
        self.vault_cmds = []
        vault = self.ondo._vault
        self.ondo._vault = lambda cmd, *a, **k: (self.vault_cmds.append(cmd), vault(cmd, *a, **k))[1]

    def wait(self, amount="20.20", timeout=900):
        def sleep(s):
            self.clock[0] += s
        return self.ondo.wait_deposit(OWNER, amount, timeout, now=lambda: self.clock[0], sleep=sleep)

    def row(self, status, size="20.10", at=None, txid="0xnew", confs=None):
        return {"size": size, "coin": "USDC", "status": status, "time": int((at or self.clock[0]) * 1000),
                "chainId": 1, "currentConfirmations": confs, "requiredConfirmations": 14, "txid": txid}

    def test_waits_through_pending_until_ondo_credits_it(self):
        self.rows = [[], [self.row("pending", confs=3)], [self.row("pending", confs=12)], [self.row("confirmed", confs=14)]]
        got = self.wait()
        self.assertEqual(got["status"], "credited")
        self.assertEqual((got["deposit"]["amountUsd"], got["deposit"]["confirmations"]), (20.1, "14/14"))
        self.assertEqual((self.reads, got["waitedS"]), (4, 45))

    def test_only_reads_on_the_kept_key_and_never_writes_the_vault(self):
        self.rows = [[self.row("confirmed")]]
        self.wait()
        self.assertNotIn("set", self.vault_cmds)
        self.assertEqual({c[0] for c in self.fake.calls}, set())

    def test_an_older_settled_deposit_of_the_same_size_is_not_this_one(self):
        old = self.row("confirmed", at=self.clock[0] - 3600, txid="0xold")
        self.rows = [[old], [old, self.row("pending")], [old, self.row("confirmed")]]
        self.assertEqual(self.wait()["status"], "credited")
        self.assertEqual(self.reads, 3)
        self.rows = [[old]]
        self.reads = 0
        got = self.wait(timeout=60)
        self.assertEqual((got["status"], got["deposit"]), ("timeout", None))

    def test_a_deposit_of_another_size_is_not_this_one(self):
        self.rows = [[self.row("confirmed", size="5")]]
        self.assertEqual(self.wait(timeout=30)["status"], "timeout")

    def test_the_owners_figure_matches_a_send_with_the_extra_percent(self):
        self.rows = [[self.row("confirmed", size="20.0990")]]
        self.assertEqual(self.wait(amount="20")["status"], "credited")

    def test_a_failed_deposit_and_a_refused_key_end_the_wait(self):
        self.rows = [[self.row("pending")], [self.row("failed")]]
        self.assertEqual(self.wait()["status"], "failed")
        self.rows, self.reads = [self.ondo.ApiError("unauthorized", "bad key", 401)], 0
        self.assertEqual(self.wait()["status"], "unreadable")

    def test_a_rate_limit_or_a_dropped_read_is_waited_out(self):
        self.rows = [self.ondo.ApiError("rate_limited", "slow down", 429), OSError("reset"), [self.row("confirmed")]]
        self.assertEqual(self.wait()["status"], "credited")

    def test_start_detaches_the_waiter_and_answers_its_pid(self):
        started = []

        class Proc:
            pid = 4242

        def popen(argv, **kw):
            started.append((argv, kw))
            return Proc()
        real = self.ondo.subprocess.Popen
        self.ondo.subprocess.Popen = popen
        try:
            got = self.run_cli("wait-deposit", "--amount", "20.20")
        finally:
            self.ondo.subprocess.Popen = real
        argv, kw = started[0]
        self.assertEqual((got["pid"], got["timeoutS"]), (4242, 900))
        self.assertTrue(kw["start_new_session"])
        self.assertEqual(argv[2:], ["wait-deposit", "--owner", OWNER.lower(), "--amount", "20.20", "--timeout", "900",
                                    "--foreground"])
        self.assertTrue(got["log"].startswith(self.tmp.name))
        self.assertIn("follow_up with pid 4242", got["next"])


if __name__ == "__main__":
    unittest.main()
