"""Copy trading: a leader's doorbell and ready, `copytrade.py`'s four commands, and a copy's exit."""
import contextlib
import io
import json
import os
import pathlib
import stat
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE.parent / "scripts"))
sys.path.insert(0, str(HERE))
import copytrade  # noqa: E402
import ondo  # noqa: E402
import venue  # noqa: E402
import test_ondo as rig  # noqa: E402
import test_venue  # noqa: E402

COPY_KEY = 0xC0B1
COPIER = rig.dev.address_of(COPY_KEY)
LEADER_KEY = 0x1EAD
LEADER = rig.dev.address_of(LEADER_KEY)
PATCHED = test_venue.PATCHED + ("COPYING", "READY_FILE")
ENV = ("BEVO_SESSION_ID", "BEVO_SERVICE_ID", "BEVO_COPY_SKILL", "BEVO_COPY_SKILLS", "BEVO_VERIFY", "BEVO_VERIFY_WALLET",
       "BEVO_VERIFY_CREDENTIAL", "BEVO_VERIFY_PENDING", "BEVO_VERIFY_SIGNATURE", "BEVO_DUTY_VERSION",
       "BEVO_SIGNER_ADDRESS", "PATH")
NOW_ISO = lambda ago=0: time.strftime("%Y-%m-%dT%H:%M:%S.000000Z", time.gmtime(time.time() - ago))  # noqa: E731


class Exchange(test_venue.Exchange):
    def __init__(self, mod):
        super().__init__(mod)
        self.liquidations = []
        self.invalidated = 0
        self.leverage_by_market = {}

    def __call__(self, method, path, body=None, token=None, api_key=None, timeout=20):
        if path.startswith("/v1/perps/liquidation_history"):
            self.calls.append((method, path, body))
            return self.liquidations
        if path == "/v1/auth/invalidate_jwt":
            self.calls.append((method, path, body))
            self.invalidated += 1
            return None
        if path.startswith("/v1/perps/leverage?market=") and self.leverage_by_market:
            self.calls.append((method, path, body))
            name = path.split("=", 1)[1]
            return [{"market": name, "leverage": self.leverage_by_market.get(name, "1")}]
        return super().__call__(method, path, body, token, api_key, timeout)


class CopyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        saved = {name: getattr(ondo, name) for name in PATCHED}
        self.addCleanup(lambda: [setattr(ondo, name, value) for name, value in saved.items()])
        env = {k: os.environ.get(k) for k in ENV}
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in env.items()])
        for k in ENV[:-1]:
            os.environ.pop(k, None)
        sleep = ondo.time.sleep
        self.addCleanup(lambda: setattr(ondo.time, "sleep", sleep))
        ondo.time.sleep = lambda s: None
        for name in ("LOGIN_PENDING_FILE", "ADDRESS_PENDING_FILE", "MARKETS_FILE", "LOCK_FILE", "RATE_FILE",
                     "WITHDRAWALS_FILE", "TRANSIT_FILE", "DEPOSIT_TO_FILE"):
            setattr(ondo, name, os.path.join(self.tmp.name, os.path.basename(getattr(ondo, name))))
        ondo.HOME = ondo.SCRATCH_DIR = self.tmp.name
        ondo.READY_FILE = os.path.join(self.tmp.name, "ready.json")
        ondo._SESSIONS.clear()
        ondo._SIGNER.clear()
        ondo.COPYING = False
        self.fake = Exchange(ondo)
        self.vault = rig.dev.LocalVault()
        self.butler = rig.dev.FakeButler(ondo, COPY_KEY)
        self.butler.auto = True
        ondo._http, ondo._vault, ondo._butler = self.fake, self.vault, self.butler
        # A refresh of the Platforms row is a background process: none here.
        spawn = ondo._spawn
        self.addCleanup(lambda: setattr(ondo, "_spawn", spawn))
        ondo._spawn = lambda argv: None

    # -- rigs -------------------------------------------------------------------------------

    def in_duty(self, copy=False, service="svc-1"):
        os.environ["BEVO_SESSION_ID"] = f"agent:main:bevo:duty:{service}"
        os.environ["BEVO_SERVICE_ID"] = service
        if copy:
            # As today's runtime gives a copy duty its pinned skills: the list, not BEVO_COPY_SKILL.
            os.environ["BEVO_COPY_SKILLS"] = json.dumps([{"name": "ondoperps-xyz"}])
        ondo.IN_DUTY = True

    def account(self, wallet=COPIER, **session):
        self.vault("set", wallet.lower(), send=json.dumps({
            "termsAccepted": True, "accountId": "42", "token": "jwt", "expirationSecs": int(time.time()) + 3600,
            "apiKey": {"keyId": "k", "secret": "s", "scopes": ["trade", "transfer"]}, **session}))
        self.fake.terms = 1
        self.fake.key_scopes["k"] = ["trade", "transfer"]

    def margin(self, available, wallet=None):
        wallet = available if wallet is None else wallet
        self.fake.balance = {**self.fake.balance, "availableMargin": str(available), "marginBalance": str(wallet),
                             "walletBalance": str(wallet), "withdrawableMargin": str(available)}

    def bevo_copy(self, answer='{"sent": true}'):
        """A `bevo-copy` launcher on PATH that records each call."""
        bin_dir = pathlib.Path(self.tmp.name) / "bin"
        bin_dir.mkdir(exist_ok=True)
        log = bin_dir / "calls"
        exe = bin_dir / "bevo-copy"
        exe.write_text(f"#!/bin/sh\necho \"$1\" >> {log}\necho '{answer}'\n")
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
        os.environ["PATH"] = f"{bin_dir}:{os.environ.get('PATH', '')}"
        return lambda: log.read_text().split() if log.exists() else []

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = copytrade.cli(list(argv))
        return code, json.loads(out.getvalue())

    def action(self, verb="open", side="long", **over):
        a = {"v": 3, "verb": verb, "side": side, "venue": "ondoperps-xyz", "market": "perps",
             "instrument": {"positionKey": "NVDA-USD.P", "name": "NVDA-USD.P", "leverage": 5, "market": "perps"},
             "size": {"basis": "cash", "cashFraction": 0.5} if verb == "open" else
             {"basis": "position", "positionFraction": 0.5},
             "leaderFill": {"price": 100.0, "priceUsd": 100.0}, "book": {"cashUsd": 0},
             "expiresAt": NOW_ISO(-120)}
        a.update(over)
        return json.dumps(a)


class LeaderTest(CopyTest):
    def placed(self, filled="5"):
        return {"orderId": "o7", "filledSize": filled}

    def test_a_leader_s_confirmed_fill_carries_its_key_and_rings_the_doorbell(self):
        calls = self.bevo_copy()
        self.in_duty()
        self.account(LEADER)
        report = ondo.leader_report(LEADER.lower(), "open", self.placed())
        self.assertEqual(report, {"schema": 1, "idempotencyKey": "ondoperps-xyz:42:o7"})
        ondo.ring_doorbell()
        self.assertEqual(calls(), ["doorbell"])

    def test_a_chat_a_copy_and_the_verifier_say_nothing(self):
        calls = self.bevo_copy()
        self.account(LEADER)
        self.assertIsNone(ondo.leader_report(LEADER.lower(), "open", self.placed()))  # a chat
        self.in_duty(copy=True)
        self.assertIsNone(ondo.leader_report(LEADER.lower(), "open", self.placed()))  # a copy duty
        os.environ.pop("BEVO_COPY_SKILLS")
        os.environ["BEVO_COPY_SKILL"] = "{}"
        self.assertIsNone(ondo.leader_report(LEADER.lower(), "open", self.placed()))  # one on an older runtime
        os.environ.pop("BEVO_COPY_SKILL")
        os.environ["BEVO_VERIFY"] = "1"
        self.assertIsNone(ondo.leader_report(LEADER.lower(), "open", self.placed()))  # the verifier
        os.environ.pop("BEVO_VERIFY")
        ondo.COPYING = True
        self.assertIsNone(ondo.leader_report(LEADER.lower(), "open", self.placed()))  # copytrade.py's own
        ondo.ring_doorbell()
        ondo.note_ready(ondo.Decimal(500))
        self.assertEqual(calls(), [])

    def test_nothing_filled_is_no_report(self):
        self.in_duty()
        self.account(LEADER)
        self.assertIsNone(ondo.leader_report(LEADER.lower(), "open", self.placed("0")))
        self.assertIsNone(ondo.leader_report(LEADER.lower(), "stops", self.placed()))

    def test_ready_is_said_once_per_duty_version_and_only_with_the_minimum_free(self):
        calls = self.bevo_copy()
        self.in_duty()
        os.environ["BEVO_DUTY_VERSION"] = "3"
        ondo.note_ready(ondo.Decimal("9.99"))
        self.assertEqual(calls(), [])
        ondo.note_ready(ondo.Decimal(10))
        ondo.note_ready(ondo.Decimal(10))
        self.assertEqual(calls(), ["ready"])
        os.environ["BEVO_DUTY_VERSION"] = "4"
        ondo.note_ready(ondo.Decimal(10))
        self.assertEqual(calls(), ["ready", "ready"])

    def test_an_image_without_bevo_copy_is_silent_and_the_trade_goes_on(self):
        os.environ["PATH"] = self.tmp.name
        self.in_duty()
        self.assertIsNone(ondo.bevo_copy("doorbell"))
        ondo.ring_doorbell()
        ondo.note_ready(ondo.Decimal(100))


class SetupTest(CopyTest):
    def setUp(self):
        super().setUp()
        self.in_duty(copy=True)

    def wallet(self, base="0", eth="0"):
        self.butler.wallets = [{"address": COPIER, "walletId": "w9", "boundDutyId": "svc-1", "status": "active",
                                "balances": [{"symbol": "USDC", "chainId": 8453, "amount": base},
                                             {"symbol": "USDC", "chainId": 1, "amount": eth}]}]

    def setup(self, key="copysetup:svc-1:1", usd=None):
        return copytrade.copy_setup(key, usd)

    def test_it_signs_in_bridges_sends_and_is_ready_once_ondo_credits_it(self):
        self.wallet(base="50")
        self.margin(0)
        got = self.setup()
        self.assertEqual(got["ready"], False)
        # Signed in by the copy's own wallet, Ondo's terms accepted, and the wallet made the withdrawal address.
        self.assertEqual((self.fake.terms, bool(self.fake.address_book), self.fake.signer.lower()), (1, True, COPIER.lower()))
        self.assertEqual(len(self.butler.trades), 1)
        bridge = self.butler.trades[0]
        self.assertEqual(bridge[bridge.index("--amount-in") + 1], "50")
        # bevo-server runs a copy's setup bridge only when it names no wallet: it picks the copy's own.
        self.assertNotIn("--wallet", bridge)
        self.wallet(base="0", eth="49.5")
        self.setup()
        self.assertEqual(len(self.butler.sends), 1)
        self.assertEqual(self.setup(), {"ready": False, "reason": "setting_up", "stage": "crediting"})
        self.margin("49.4")
        self.assertEqual(self.setup(), {"ready": True})
        self.assertEqual((len(self.butler.trades), len(self.butler.sends)), (1, 1))  # never twice
        self.margin(0)
        self.assertEqual(self.setup(), {"ready": True})  # ready stays ready: the money is in positions

    def test_usd_caps_what_moves_and_the_key_keeps_its_first_budget(self):
        self.wallet(base="80")
        self.margin(0)
        self.setup(usd="30")
        bridge = self.butler.trades[0]
        self.assertEqual(bridge[bridge.index("--amount-in") + 1], "30")
        self.setup(usd="80")
        self.assertEqual(json.loads(pathlib.Path(copytrade.State("setup", "copysetup:svc-1:1").path).read_text())["budget"], "30.00")

    def test_a_budget_under_the_minimum_is_fatal_at_once(self):
        self.assertEqual(self.setup(usd="9.99"), {"ready": False, "fatal": "below_minimum"})
        self.assertEqual(self.butler.trades, [])

    def test_funding_not_yet_landed_waits_then_gives_up_below_the_minimum(self):
        self.wallet(base="4")
        self.assertEqual(self.setup()["reason"], "setting_up")
        st = copytrade.State("setup", "copysetup:svc-1:1")
        st.data["first_at"] = time.time() - copytrade.FUNDING_WAIT_S - 1
        st.save()
        self.assertEqual(self.setup(), {"ready": False, "fatal": "below_minimum"})
        self.assertEqual(self.butler.trades, [])

    def test_just_after_an_exit_it_never_sends_the_money_coming_home_back(self):
        self.wallet(base="50")
        ondo._write_private(copytrade.exit_mark(COPIER), {"at": time.time()})
        self.assertEqual(self.setup(key="copysetup:svc-1:2"), {"ready": False, "reason": "setting_up"})
        self.assertEqual(self.butler.trades, [])

    def test_it_runs_only_inside_a_duty_of_its_own(self):
        os.environ.pop("BEVO_SERVICE_ID")
        code, got = self.run_cli("copy-setup", "--idempotency-key", "k1")
        self.assertEqual((code, got["ok"], got["error"]["code"]), (2, False, "refused"))


class CopyOrderTest(CopyTest):
    def setUp(self):
        super().setUp()
        self.in_duty(copy=True)
        self.account()
        self.margin(200)

    def last_order(self):
        return [b for m, p, b in self.fake.calls if m == "POST" and p == "/v1/perps/orders"]

    def test_an_open_spends_its_share_of_the_copy_s_cash_at_the_leader_s_leverage(self):
        got = copytrade.copy(self.action(book={"cashUsd": 100}), "copy:svc-1:9")
        self.assertEqual(got["status"], "executed")
        body = self.last_order()[0]
        # Half of (100 in the wallet + 199.99 free at Ondo) is 149.995, all of it at Ondo: margin and fee
        # at 5x, priced no higher than 1% over the leader's 100 and Ondo's mid of 99.95.
        self.assertEqual((body["side"], body["price"], body["timeInForce"]), ("buy", "100.94", "IOC"))
        self.assertEqual(body["size"], "7.37")
        self.assertEqual(body["clientOrderId"], copytrade.label_of("copy:svc-1:9"))
        self.assertEqual(self.fake.leverage, "5")
        self.assertEqual(got["fill"]["venueRef"], "o1")

    def test_the_leader_s_leverage_is_capped_at_ondo_s(self):
        copytrade.copy(self.action(instrument={"positionKey": "NVDA-USD.P", "leverage": 40}), "k-cap")
        self.assertEqual(self.fake.leverage, "15")

    def test_the_same_key_never_trades_twice(self):
        first = copytrade.copy(self.action(), "k-once")
        again = copytrade.copy(self.action(), "k-once")
        self.assertEqual((first, len(self.last_order())), (again, 1))

    def test_an_order_sent_whose_answer_was_lost_is_found_by_its_label(self):
        post = self.fake.place
        lost = []

        def place(body):
            lost.append(post(body))
            raise ondo.Refused("cannot reach Ondo Perps")
        self.fake.place = place
        code, got = self.run_cli("copy", "--action", self.action(), "--idempotency-key", "k-lost")
        self.assertEqual((code, got["error"]["code"]), (1, "unreadable"))
        self.fake.place = post
        self.assertEqual(copytrade.copy(self.action(), "k-lost")["status"], "executed")
        self.assertEqual(len(lost), 1)

    def test_skips_with_the_standard_reasons(self):
        cases = {
            "expired": self.action(expiresAt=NOW_ISO(5)),
            "fraction_unknown": self.action(size={"basis": "cash", "cashFraction": 0}),
            "price_unknown": self.action(leaderFill={}),
            "unsupported": self.action(instrument={"positionKey": "NVDA-USD.P"}),
            "price_off_mark": self.action(leaderFill={"price": 90.0}),
            "nothing_held": self.action("close"),
            "below_minimum": self.action(size={"basis": "cash", "cashFraction": 0.000001}),
        }
        for i, (reason, action) in enumerate(cases.items()):
            self.assertEqual(copytrade.copy(action, f"k-skip-{i}")["reason"], reason, reason)
        self.margin("0.1")
        got = copytrade.copy(self.action(book={"cashUsd": 400}), "k-short")
        self.assertEqual(got["reason"], "venue_cash_short")
        self.assertEqual(self.last_order(), [])

    def test_an_open_against_a_position_the_other_way_is_skipped(self):
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "short", "netQuantity": "2"}]
        self.assertEqual(copytrade.copy(self.action(), "k-opp")["reason"], "opposite_held")

    def test_a_copy_without_a_signed_in_account_is_not_ready(self):
        self.vault.items.clear()
        ondo._SESSIONS.clear()
        self.assertEqual(copytrade.copy(self.action(), "k-nr")["reason"], "not_ready")

    def test_a_close_sells_its_share_of_what_is_held_reduce_only_and_wider_on_each_resend(self):
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "long", "netQuantity": "3"}]
        copytrade.copy(self.action("close"), "k-close")
        body = self.last_order()[0]
        self.assertEqual((body["side"], body["size"], body["reduceOnly"], body["price"]), ("sell", "1.5", True, "98.95"))
        copytrade.copy(self.action("close", retry=3, size={"basis": "position", "positionFraction": 1}), "k-close-4")
        body = self.last_order()[1]
        self.assertEqual((body["size"], body["price"]), ("3", "94.95"))

    def test_a_copy_s_own_fill_is_never_reported_as_a_leader_s(self):
        calls = self.bevo_copy()
        copytrade.copy(self.action(), "k-silent")
        self.assertEqual(calls(), [])


class WatchTest(CopyTest):
    def setUp(self):
        super().setUp()
        self.in_duty()
        self.account()
        self.margin(100, wallet=140)
        self.fake.leverage = "5"

    def fill(self, fid, order, side, size, price, ago, direction=None, maker=False, client=None, pnl=None, **more):
        row = {"id": fid, "orderId": order, "market": "NVDA-USD.P", "side": side, "size": str(size),
               "price": str(price), "filledCost": str(size * price), "fee": "0.05", "time": NOW_ISO(ago),
               "isMaker": maker, "direction": direction or ("openLong" if side == "buy" else "closeLong")}
        if client:
            row["clientOrderId"] = client
        if pnl is not None:
            row["pnl"] = str(pnl)
        row.update(more)
        return row

    def first_cursor(self):
        got = copytrade.copy_watch(None)
        self.assertEqual(got["fills"], [])
        return got["cursor"]

    def test_a_wallet_with_no_ondo_account_is_not_used(self):
        self.vault.items.clear()
        ondo._SESSIONS.clear()
        self.assertTrue(copytrade.copy_watch(None)["notUsed"])

    def test_the_first_read_returns_no_fills_and_a_cursor_after_the_newest(self):
        self.fake.fills = [self.fill("f1", "o1", "buy", 1, 100, 3600)]
        got = copytrade.copy_watch(None)
        self.assertEqual((got["fills"], got["equityUsd"], got["cashUsd"]), ([], 140.0, 100.0))
        self.assertEqual(got["subaccounts"], {"total": 1, "readable": 1})
        self.assertIn("cursor", got)

    def test_a_fill_a_moment_ago_waits_for_the_positions(self):
        self.fake.fills = [self.fill("f1", "o1", "buy", 1, 100, 2)]
        with self.assertRaises(copytrade.Unreadable):
            copytrade.copy_watch(None)

    def test_an_open_then_a_close_are_reported_with_their_keys_spend_and_share(self):
        cursor = self.first_cursor()
        self.fake.fills = [self.fill("f3", "o2", "sell", 1, 110, 60, pnl=10),
                           self.fill("f1", "o1", "buy", 1.5, 100, 120), self.fill("f2", "o1", "buy", 0.5, 100, 120)]
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "long", "netQuantity": "1", "leverage": "5"}]
        got = copytrade.copy_watch(cursor)
        opened, closed = got["fills"]
        self.assertEqual((opened["idempotencyKey"], opened["verb"], opened["side"]), ("ondoperps-xyz:42:o1", "open", "long"))
        self.assertEqual((opened["fill"]["quantity"], opened["fill"]["amountUsd"], opened["route"]), (2.0, 200.0, "ioc"))
        self.assertEqual(opened["instrument"], {"positionKey": "NVDA-USD.P", "name": "NVDA-USD.P", "leverage": 5})
        # $200 at 5x: $40 of margin and $0.10 of fees, from what was free before it.
        self.assertEqual(opened["spendUsd"], 40.1)
        self.assertGreaterEqual(opened["venueCashBeforeUsd"], opened["spendUsd"])
        self.assertEqual((closed["verb"], closed["positionFraction"], closed["fill"]["realisedUsd"]), ("close", 0.5, 9.95))
        self.assertNotIn("spendUsd", closed)
        # Read again from the cursor: nothing is reported twice.
        self.assertEqual(copytrade.copy_watch(got["cursor"])["fills"], [])

    def test_a_fill_through_zero_is_a_close_and_an_open(self):
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "long", "netQuantity": "1", "leverage": "5"}]
        cursor = self.first_cursor()
        self.fake.fills = [self.fill("f1", "o1", "sell", 3, 100, 60, direction="flipLongToShort", pnl=0)]
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "short", "netQuantity": "2", "leverage": "5"}]
        close, opened = copytrade.copy_watch(cursor)["fills"]
        self.assertEqual((close["verb"], close["fill"]["quantity"], close["positionFraction"]), ("close", 1.0, 1.0))
        self.assertEqual((opened["verb"], opened["side"], opened["fill"]["quantity"]), ("open", "short", 2.0))
        self.assertEqual(opened["idempotencyKey"], "ondoperps-xyz:42:o1:flip")

    def test_a_resting_order_s_fills_each_have_their_own_key_and_carry_its_label(self):
        cursor = self.first_cursor()
        self.fake.fills = [self.fill("f1", "o1", "buy", 1, 100, 90, maker=True, client="cp-abc"),
                           self.fill("f2", "o1", "buy", 1, 100, 60, maker=True, client="cp-abc")]
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "long", "netQuantity": "2", "leverage": "5"}]
        keys = [(f["idempotencyKey"], f["route"], f["clientRef"]) for f in copytrade.copy_watch(cursor)["fills"]]
        self.assertEqual(keys, [("ondoperps-xyz:42:o1:f1", "gtc", "cp-abc"), ("ondoperps-xyz:42:o1:f2", "gtc", "cp-abc")])

    def test_a_liquidation_or_auto_deleverage_is_forced(self):
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "long", "netQuantity": "2", "leverage": "5"}]
        cursor = self.first_cursor()
        self.fake.fills = [self.fill("f1", "o1", "sell", 1, 80, 60, isADL=True),
                           self.fill("f2", "o9", "sell", 1, 80, 30)]
        self.fake.liquidations = [{"id": "l1", "initiatedAt": NOW_ISO(40), "time": NOW_ISO(35)}]
        self.fake.positions = []
        got = copytrade.copy_watch(cursor)["fills"]
        self.assertEqual([f.get("forced") for f in got], [True, True])

    def test_positions_that_do_not_match_the_fills_yet_are_read_again(self):
        cursor = self.first_cursor()
        self.fake.fills = [self.fill("f1", "o1", "buy", 1, 100, 30)]
        with self.assertRaises(copytrade.Unreadable):
            copytrade.copy_watch(cursor)

    def test_flows_count_deposits_withdrawals_to_the_wallet_and_money_sent_elsewhere(self):
        self.fake.deposits = [{"size": "50", "usdValue": "50", "transactionStatus": "SUCCESS"},
                              {"size": "9", "transactionStatus": "PENDING"}]
        self.fake.withdrawal_rows = [
            {"size": "20", "transactionStatus": "SUCCESS", "address": ondo.checksum(COPIER), "usdFee": "1"},
            {"size": "5", "transactionStatus": "PENDING", "address": "0x" + "33" * 20, "usdFee": "1"},
            {"size": "7", "transactionStatus": "FAILURE", "address": ondo.checksum(COPIER)}]
        got = copytrade.copy_watch(None)
        self.assertEqual(got["flows"], {"depositedUsd": 50.0, "withdrawnUsd": 20.0, "transferredOutUsd": 6.0})
        self.assertEqual(got["account"]["inTransitUsd"], 14.0)

    def test_the_verifier_reads_on_its_own_key_and_asks_for_a_grant_without_one(self):
        os.environ.update({"BEVO_VERIFY": "1", "BEVO_VERIFY_WALLET": COPIER})
        os.environ.pop("BEVO_SERVICE_ID")
        code, got = self.run_cli("copy-watch")
        self.assertEqual((code, got["error"]["code"]), (1, "no_credential"))
        os.environ["BEVO_VERIFY_CREDENTIAL"] = json.dumps({"noAccount": True})
        self.assertEqual(self.run_cli("copy-watch")[1]["error"]["code"], "no_credential")
        self.fake.key_scopes["ro"] = []
        os.environ["BEVO_VERIFY_CREDENTIAL"] = json.dumps({"keyId": "ro", "secret": "x"})
        code, got = self.run_cli("copy-watch")
        self.assertEqual((code, got["ok"], got["equityUsd"]), (0, True, 140.0))
        self.assertEqual(self.butler.calls, [])  # no Butler command, no vault
        self.assertEqual({m for m, _, _ in self.fake.calls}, {"GET"})
        os.environ["BEVO_VERIFY_CREDENTIAL"] = json.dumps({"keyId": "gone", "secret": "x"})
        self.assertEqual(self.run_cli("copy-watch")[1]["error"]["code"], "no_credential")
        self.assertEqual(self.run_cli("copy-setup", "--idempotency-key", "k")[0], 2)


class GrantTest(CopyTest):
    def setUp(self):
        super().setUp()
        os.environ.update({"BEVO_VERIFY": "1", "BEVO_VERIFY_WALLET": LEADER})

    def sign(self, message, key=LEADER_KEY):
        return rig.dev.sign_digest(key, ondo.personal_digest(message))

    def test_the_leader_signs_in_once_and_gets_a_key_that_can_only_read(self):
        self.fake.terms = 1
        self.fake.key_scopes["old"] = []
        self.fake.key_names["old"] = copytrade.GRANT_KEY_NAME
        self.fake.key_scopes["trading"] = ["trade", "transfer"]
        ask = copytrade.copy_grant(None, None)
        need = ask["needsSignature"]
        self.assertEqual(need["kind"], "personalMessage")
        self.assertTrue(need["payload"].startswith(f"{ondo.APP_HOST} wants you to sign in"))
        done = copytrade.copy_grant(ask["pending"], self.sign(need["payload"]))
        cred = done["credential"]
        self.assertEqual((self.fake.key_scopes[cred["keyId"]], done["expiresAt"]), ([], None))
        made = self.fake.posts("/v1/api_keys")[0][2]
        self.assertEqual(made, {"name": copytrade.GRANT_KEY_NAME, "scopes": []})
        # The earlier grant's key goes; the duty's own trading key stays; every session ends.
        self.assertEqual((self.fake.deleted_keys, "trading" in self.fake.key_scopes), (["old"], True))
        self.assertEqual(self.fake.invalidated, 1)

    def test_a_signature_that_is_not_the_leader_s_makes_nothing(self):
        ask = copytrade.copy_grant(None, None)
        with self.assertRaises(ondo.Refused):
            copytrade.copy_grant(ask["pending"], self.sign(ask["needsSignature"]["payload"], key=COPY_KEY))
        self.assertEqual(self.fake.posts("/v1/api_keys"), [])

    def test_a_key_ondo_made_with_scopes_is_deleted_and_refused(self):
        real = self.fake.__class__.__call__

        def scoped(fake, method, path, body=None, token=None, api_key=None, timeout=20):
            got = real(fake, method, path, body, token, api_key, timeout)
            if path == "/v1/api_keys" and method == "POST":
                got["scopes"] = ["trade"]
            return got
        ondo._http = lambda *a, **k: scoped(self.fake, *a, **k)
        ask = copytrade.copy_grant(None, None)
        with self.assertRaises(ondo.Refused):
            copytrade.copy_grant(ask["pending"], self.sign(ask["needsSignature"]["payload"]))
        self.assertEqual(len(self.fake.deleted_keys), 1)

    def test_no_account_to_read_answers_so_without_failing(self):
        self.fake.grants_api_keys = False
        ask = copytrade.copy_grant(None, None)
        done = copytrade.copy_grant(ask["pending"], self.sign(ask["needsSignature"]["payload"]))
        self.assertEqual(done, {"credential": {"noAccount": True}, "expiresAt": None})

    def test_it_runs_only_in_the_verifier(self):
        os.environ.pop("BEVO_VERIFY")
        self.assertEqual(self.run_cli("copy-grant")[0], 2)


class ExitTest(CopyTest):
    """What a copy's exit adds to venue.py's keyed teardown (test_venue covers the teardown itself)."""

    def setUp(self):
        super().setUp()
        self.in_duty(copy=True)
        self.account()
        os.environ["BEVO_SIGNER_ADDRESS"] = COPIER

    def withdraw(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = venue.main(["withdraw", *argv])
        return code, json.loads(out.getvalue()) if out.getvalue() else None

    def test_a_copy_stop_s_orders_carry_the_label_the_server_sanctions_the_exit_by(self):
        self.margin(60)
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "long", "netQuantity": "2", "usedMargin": "40"}]
        self.withdraw("--walletid", "w9", "--address", COPIER, "--all", "--json", "--idempotency-key", "copyexit:77")
        close = [b for m, p, b in self.fake.calls if m == "POST" and p == "/v1/perps/orders"][0]
        self.assertTrue(close["clientOrderId"].startswith(copytrade.label_of("copyexit:77") + "-"))

    def test_an_older_copy_program_s_exit_with_its_key_alone(self):
        self.margin(30)
        code, got = self.withdraw("--idempotency-key", "copyexit:78")
        self.assertEqual((code, got["ok"], got["mode"], got["holdUntil"]), (0, True, "all", None))
        self.assertEqual(self.fake.posts("/v1/withdraw")[0][2]["address"].lower(), COPIER.lower())

    def test_an_exit_that_emptied_the_account_holds_the_next_setup_back(self):
        self.margin("0.5")
        code, got = self.withdraw("--walletid", "w9", "--address", COPIER, "--all", "--json",
                                  "--idempotency-key", "copyexit:79")
        self.assertEqual((code, got["empty"]), (0, True))
        self.assertGreater(copytrade.exited_at(COPIER), time.time() - 60)

    def test_a_duty_delete_s_teardown_marks_nothing(self):
        self.margin("0.5")
        self.withdraw("--walletid", "w9", "--address", COPIER, "--all", "--json", "--idempotency-key", "dutydel:1")
        self.assertEqual(copytrade.exited_at(COPIER), 0)


if __name__ == "__main__":
    unittest.main()
