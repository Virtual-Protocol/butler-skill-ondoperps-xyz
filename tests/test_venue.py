"""`scripts/venue.py`: what a duty wallet holds at Ondo, and closing it out."""
import contextlib
import hashlib
import io
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE.parent / "scripts"))
sys.path.insert(0, str(HERE))
import ondo  # noqa: E402
import venue  # noqa: E402
import test_ondo as rig  # noqa: E402

DUTY_KEY = 0xD07
DUTY = rig.dev.address_of(DUTY_KEY)
PATCHED = ("_http", "_vault", "_butler", "IN_DUTY", "KEYS_PERSIST", "SCRATCH_DIR", "HOME", "LOGIN_PENDING_FILE",
           "ADDRESS_PENDING_FILE", "MARKETS_FILE", "LOCK_FILE", "RATE_FILE", "WITHDRAWALS_FILE", "TRANSIT_FILE",
           "DEPOSIT_TO_FILE", "wallet_usdc")


class Exchange(rig.FakeOndo):
    def __init__(self, mod):
        super().__init__(mod)
        self.deposits = []
        self.withdrawal_rows = []
        self.depth = None
        self.balance = {**self.balance, "marginBalance": "0", "walletBalance": "0", "availableMargin": "0",
                        "withdrawableMargin": "0"}

    def __call__(self, method, path, body=None, token=None, api_key=None, timeout=20):
        if path.startswith("/v1/perps/depth") and self.depth is not None:
            self.calls.append((method, path, body))
            return self.depth
        if path == "/v1/wallet/deposits":
            self.calls.append((method, path, body))
            return self.deposits
        if path == "/v1/wallet/withdrawals":
            self.calls.append((method, path, body))
            return self.withdrawal_rows
        if path == "/v1/auth/erc-4361/address_book/complete_challenge":
            self.signer = self.mod.recover(self.mod.personal_digest(self.message), body["signature"])
            self.address_book.append({"withdrawalAddress": self.mod.checksum(DUTY)})
            return None
        return super().__call__(method, path, body, token, api_key, timeout)


class VenueTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        saved = {name: getattr(ondo, name) for name in PATCHED}
        self.addCleanup(lambda: [setattr(ondo, name, value) for name, value in saved.items()])
        sleep = ondo.time.sleep
        self.addCleanup(lambda: setattr(ondo.time, "sleep", sleep))
        ondo.time.sleep = lambda s: None
        for name in ("LOGIN_PENDING_FILE", "ADDRESS_PENDING_FILE", "MARKETS_FILE", "LOCK_FILE", "RATE_FILE",
                     "WITHDRAWALS_FILE", "TRANSIT_FILE", "DEPOSIT_TO_FILE"):
            setattr(ondo, name, os.path.join(self.tmp.name, os.path.basename(getattr(ondo, name))))
        ondo.HOME = ondo.SCRATCH_DIR = self.tmp.name
        ondo._SESSIONS.clear()
        ondo._SIGNER.clear()
        self.fake = Exchange(ondo)
        self.vault = rig.dev.LocalVault()
        self.butler = rig.dev.FakeButler(ondo, DUTY_KEY)
        self.butler.auto = True
        ondo._http, ondo._vault, ondo._butler = self.fake, self.vault, self.butler
        ondo.wallet_usdc = lambda address: ondo.Decimal("7.5")
        os.environ["BEVO_SIGNER_ADDRESS"] = DUTY
        self.addCleanup(lambda: os.environ.pop("BEVO_SIGNER_ADDRESS", None))

    def account(self, **session):
        """A duty wallet that has an Ondo account, as its own duty left it in the vault."""
        self.vault("set", DUTY, send=json.dumps({"termsAccepted": True, "accountId": "42", "token": "jwt",
                                                  "expirationSecs": int(time.time()) + 3600,
                                                  "apiKey": {"keyId": "k", "secret": "s",
                                                             "scopes": ["trade", "transfer"]}, **session}))
        self.fake.terms = 1
        self.fake.key_scopes["k"] = ["trade", "transfer"]

    def cash(self, usd):
        self.fake.balance = {**self.fake.balance, "marginBalance": usd, "walletBalance": usd, "withdrawableMargin": usd}

    def position(self):
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "long", "netQuantity": "5", "usedMargin": "100"}]

    def resting(self):
        self.fake.orders["rest"] = {"orderId": "o9", "market": "NVDA-USD.P", "side": "buy", "type": "limit",
                                    "price": "90", "size": "2", "filledSize": "0", "status": "open"}

    def cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = venue.main([*argv, "--walletid", "w1", "--address", DUTY, "--json"])
        return code, json.loads(out.getvalue()) if out.getvalue() else None

    def empty(self, report):
        return (report["readable"] and not report["positions"] and not report["orders"]
                and report["freeUsd"] < 0.01 and report["inTransitUsd"] < 0.01)


class SolanaWalletTest(VenueTest):
    def test_a_duty_s_solana_wallet_is_empty_and_never_blocks_a_delete(self):
        sol = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"
        for argv, expect in ((["precheck"], None), (["withdraw", "--all"], "all")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = venue.main([*argv, "--walletid", "w2", "--address", sol, "--json"])
            got = json.loads(out.getvalue())
            self.assertEqual(code, 0)
            if expect is None:
                self.assertTrue(self.empty(got))
            else:
                self.assertEqual((got["mode"], got["moved"], got["pending"], got["kept"]), (expect, [], [], []))
        self.assertEqual(self.fake.calls, [])


class PrecheckTest(VenueTest):
    def test_a_wallet_with_no_ondo_account_is_readable_and_empty(self):
        code, got = self.cli("precheck")
        self.assertEqual((code, got["venue"], self.empty(got)), (0, "ondoperps-xyz", True))
        self.assertEqual(self.fake.calls, [])

    def test_it_lists_what_the_account_holds_and_changes_nothing(self):
        self.account()
        self.cash("250")
        self.position()
        self.resting()
        self.fake.deposits = [{"size": "40", "status": "pending"}, {"size": "10", "status": "complete"}]
        _, got = self.cli("precheck")
        self.assertEqual((got["readable"], got["freeUsd"], got["inTransitUsd"]), (True, 150.0, 40.0))
        self.assertEqual(got["positions"], [{"key": "NVDA-USD.P", "title": "NVDA-USD.P long 5", "valueUsd": 100.0,
                                             "closable": True}])
        self.assertEqual(got["orders"], [{"key": "o9", "title": "buy 2 NVDA-USD.P at 90", "reservedUsd": None}])
        self.assertEqual({method for method, _, _ in self.fake.calls}, {"GET"})
        self.assertEqual(self.butler.calls, [])

    def test_a_withdrawal_still_on_its_way_is_not_empty(self):
        self.account()
        self.fake.withdrawal_rows = [{"size": "25", "status": "WITHDRAWAL_PENDING"}]
        _, got = self.cli("precheck")
        self.assertEqual((got["inTransitUsd"], self.empty(got)), (25.0, False))

    def test_a_withdrawal_ondo_reports_done_is_not_in_transit(self):
        # Ondo's list says WITHDRAWAL_SUCCESS once the money has left (seen 2026-11-30): a finished
        # withdrawal must never hold a duty's delete up as "in transit" for good.
        self.account()
        self.fake.withdrawal_rows = [{"size": "1", "status": "WITHDRAWAL_SUCCESS"},
                                     {"size": "2", "status": "WITHDRAWAL_FAILURE"}]
        _, got = self.cli("precheck")
        self.assertEqual((got["inTransitUsd"], self.empty(got)), (0.0, True))
        self.assertEqual([ondo.transfer_status(s) for s in ("WITHDRAWAL_SUCCESS", "WITHDRAWAL_PENDING", "confirmed",
                                                             "failure", "DEPOSIT_PENDING")],
                         ["complete", "pending", "confirmed", "failed", "pending"])

    def test_less_than_ondo_s_fee_is_held_and_does_not_block(self):
        self.account()
        self.cash("0.60")
        _, got = self.cli("precheck")
        self.assertTrue(self.empty(got))
        self.assertEqual(got["held"][0]["valueUsd"], 0.6)

    def test_an_account_that_cannot_be_read_is_unreadable_never_empty(self):
        self.account(token=None, apiKey=None)
        _, got = self.cli("precheck")
        self.assertEqual((got["readable"], got["positions"]), (False, []))
        self.assertIn("NO_CREDENTIAL", got["reason"])
        ondo._vault = lambda *a, **k: (_ for _ in ()).throw(ondo.Refused("no vault here"))
        _, got = self.cli("precheck")
        self.assertFalse(got["readable"])


class CloseOutTest(VenueTest):
    def test_precheck_prints_the_numbers_close_out_reads(self):
        self.account()
        self.cash("250")
        self.position()
        self.resting()
        fetch = venue.portfolio.session_fetch(DUTY)
        view = venue.close_out(DUTY, fetch)
        got = venue.precheck(DUTY, fetch)
        self.assertEqual((got["freeUsd"], got["inTransitUsd"], got["orders"]),
                         (view["freeUsd"], view["inTransitUsd"], view["orders"]))
        self.assertEqual([(p["key"], p["valueUsd"], p["closable"]) for p in got["positions"]],
                         [(p["key"], p["valueUsd"], p["closable"]) for p in view["positions"]])
        row = view["positions"][0]
        self.assertEqual((row["size"], row["fairPrice"], row["fairSource"], row["closePrice"], row["entryPrice"],
                          row["expiresAt"], view["holdUntil"]), (5.0, 100.0, "mark", 99.9, 100.0, None, None))
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "short", "netQuantity": "-5", "usedMargin": "100"}]
        self.assertEqual(venue.close_out(DUTY, venue.portfolio.session_fetch(DUTY))["positions"][0]["size"], -5.0)
        self.assertEqual(sorted(k for k in view if not k.startswith("_")),
                         ["freeUsd", "held", "holdUntil", "inTransitUsd", "moves", "orders", "positions", "steps"])
        self.assertEqual((got["steps"], got["moves"]), (view["steps"], view["moves"]))

    def test_a_book_too_far_from_fair_or_without_the_size_is_not_closable(self):
        self.account()
        self.cash("50")
        self.position()
        self.fake.depth = {"asks": [["100", "5"]], "bids": [["60", "5"]]}
        self.assertEqual(self.cli("precheck")[1]["positions"][0]["closable"], False)
        self.fake.depth = {"asks": [["100", "5"]], "bids": [["99.9", "2"]]}
        self.assertEqual(self.cli("precheck")[1]["positions"][0]["closable"], False)
        self.fake.depth = {"asks": [["100", "5"]], "bids": []}
        self.assertEqual(self.cli("precheck")[1]["positions"][0]["closable"], False)

    def view(self):
        return venue.close_out(DUTY, venue.portfolio.session_fetch(DUTY))

    def entry(self, view):
        return round(view["freeUsd"] + sum(p["valueUsd"] for p in view["positions"])
                     + sum(o["reservedUsd"] or 0 for o in view["orders"]), 2)

    def test_the_entry_adds_up_to_ondo_s_equity_in_profit_in_loss_and_with_a_resting_order(self):
        self.account()
        cases = (("260", "10", False, 110.0, 150.0), ("230", "-20", False, 80.0, 150.0),
                 ("250", "0", True, 100.0, 150.0), ("40", "-130", False, 0.0, 40.0))
        for margin_balance, pnl, rest, position, free in cases:
            self.fake.orders.clear()
            self.fake.balance = {**self.fake.balance, "marginBalance": margin_balance, "withdrawableMargin": "1",
                                 "availableMargin": "1"}
            self.fake.positions = [{"market": "NVDA-USD.P", "direction": "long", "netQuantity": "5",
                                    "usedMargin": "100", "unrealizedPnl": pnl}]
            if rest:
                self.resting()
            view = self.view()
            self.assertEqual((view["positions"][0]["valueUsd"], view["freeUsd"]), (position, free), margin_balance)
            self.assertEqual(self.entry(view), float(margin_balance))
            self.assertEqual(self.entry(view), venue.portfolio.to_portfolio(
                DUTY, view["_balance"], view["_positions"], view["_orders"])["valueUsd"])

    def test_a_loss_beyond_one_position_s_margin_never_counts_more_than_the_equity(self):
        self.account()
        self.fake.balance = {**self.fake.balance, "marginBalance": "50"}
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "long", "netQuantity": "5", "usedMargin": "100",
                                "unrealizedPnl": "-150"},
                               {"market": "TSLA-USD.P", "direction": "short", "netQuantity": "-1", "usedMargin": "100",
                                "unrealizedPnl": "0"}]
        view = self.view()
        self.assertEqual(([p["valueUsd"] for p in view["positions"]], view["freeUsd"]), ([0.0, 50.0], 0))
        self.assertEqual(self.entry(view), 50.0)

    def test_ondo_s_fee_is_not_taken_off_and_dust_is_held_only_with_no_position(self):
        self.account()
        self.cash("50")
        self.assertEqual(self.view()["freeUsd"], 50.0)
        self.cash("0.8")
        view = self.view()
        self.assertEqual((view["freeUsd"], view["held"][0]["key"], view["held"][0]["valueUsd"]), (0, "dust", 0.8))
        self.assertEqual(view["steps"][2], {"key": "withdraw", "label": venue.STEP_LABELS["withdraw"],
                                            "state": "skipped", "usd": 0, "reason": "below_minimum"})

    def test_steps_run_in_order_and_are_all_skipped_with_nothing_to_do(self):
        self.account()
        view = self.view()
        self.assertEqual([(s["key"], s["state"]) for s in view["steps"]],
                         [("cancel_orders", "skipped"), ("close_positions", "skipped"), ("withdraw", "skipped")])
        self.assertEqual([(s["key"], s["state"]) for s in venue._empty()["steps"]],
                         [("cancel_orders", "skipped"), ("close_positions", "skipped"), ("withdraw", "skipped")])
        self.cash("250")
        self.position()
        self.resting()
        self.fake.depth = {"asks": [["100", "5"]], "bids": [["60", "5"]]}
        steps = self.view()["steps"]
        self.assertEqual([(s["key"], s["state"], s.get("count"), s.get("usd")) for s in steps],
                         [("cancel_orders", "current", 1, None), ("close_positions", "pending", 1, None),
                          ("withdraw", "pending", None, 150.0)])
        self.assertEqual(steps[1]["reason"], "price_too_far")
        self.fake.orders.clear()
        self.fake.depth = None
        self.assertEqual([s["state"] for s in self.view()["steps"]], ["skipped", "current", "pending"])

    def test_close_verdict_edges(self):
        self.assertEqual(venue.close_verdict("long", 5, 100.0, 90.0, True), (True, None))
        self.assertEqual(venue.close_verdict("long", 5, 100.0, 89.0, True), (False, "price_too_far"))
        self.assertEqual(venue.close_verdict("short", 1, 5.0, 5.9, True), (True, None))
        self.assertEqual(venue.close_verdict("short", 1, 5.0, 6.1, True), (False, "price_too_far"))
        self.assertEqual(venue.close_verdict("long", 1, 5.0, None, True), (False, "no_counterparty"))
        self.assertEqual(venue.close_verdict("long", 1, 5.0, 5.0, False), (False, "no_counterparty"))
        self.assertEqual(venue.worst_price("long", 5, 100.0), 90.0)
        self.assertEqual(venue.worst_price("short", 0.5, 2.0), 4.0)


class InTransitTest(VenueTest):
    def sent(self, usd="40", key="k:withdraw", ago=60, kind="withdrawal", **extra):
        ondo.transit_add(DUTY, kind, ondo.D(usd), key)
        ondo.transit_update(DUTY, key, at=time.time() - ago, **extra)

    def test_a_withdrawal_is_recorded_before_it_is_sent_and_counts_until_ondo_says_it_landed(self):
        self.account()
        self.cash("50")
        self.cli("withdraw", "--cash")
        rec = ondo.transit_records(DUTY)
        self.assertEqual([(r["kind"], r["usd"], r["id"]) for r in rec], [("withdrawal", "49", "w1")])
        _, got = self.cli("precheck")
        self.assertEqual((got["readable"], got["inTransitUsd"]), (True, 49.0))
        ref = rec[0]["ref"]
        self.fake.withdrawals[ref] = {"withdrawal_id": "w1", "withdrawal_status": "complete"}
        self.fake.withdrawal_rows = [{"withdrawal_id": "w1", "size": "49", "status": "WITHDRAWAL_SUCCESS"}]
        _, got = self.cli("precheck")
        self.assertEqual((got["readable"], got["inTransitUsd"]), (True, 0.0))

    def test_the_transit_is_read_before_the_account(self):
        self.account()
        self.cash("50")
        self.fake.calls.clear()
        venue.close_out(DUTY, venue.portfolio.session_fetch(DUTY))
        paths = [p for _, p, _ in self.fake.calls]
        self.assertLess(paths.index("/v1/wallet/withdrawals"), paths.index("/v1/perps/balance"))

    def test_a_withdrawal_is_one_out_move_with_the_wallet_read_before_it_and_kept_30_minutes_once_landed(self):
        self.account()
        self.cash("50")
        self.cli("withdraw", "--cash")
        self.cash("1")
        rec = ondo.transit_records(DUTY)[0]
        _, got = self.cli("precheck")
        move = got["moves"][0]
        self.assertEqual((move["dir"], move["usd"], move["wallet"]["chainId"], move["wallet"]["token"],
                          move["wallet"]["balance"]), ("out", 49.0, 1, ondo.USDC_ETHEREUM, 7.5))
        self.assertNotIn("maxFeeUsd", move)
        self.assertLessEqual(move["wallet"]["at"], move["startedAt"])
        self.assertEqual(got["inTransitUsd"], sum(m["usd"] for m in got["moves"] if "deliveredAt" not in m))
        fetch = venue.portfolio.session_fetch(DUTY)
        view = venue.close_out(DUTY, fetch)
        self.assertEqual((view["moves"], view["inTransitUsd"], view["steps"]), (got["moves"], got["inTransitUsd"], got["steps"]))
        self.assertEqual((got["steps"][2]["state"], got["steps"][2]["usd"]), ("current", 49.0))
        self.fake.withdrawal_rows = [{"withdrawal_id": "w1", "size": "49", "status": "WITHDRAWAL_SUCCESS", "txid": "0xabc"}]
        landed = self.cli("precheck")[1]
        self.assertEqual(([m["id"] for m in landed["moves"]], landed["inTransitUsd"]), ([move["id"]], 0))
        self.assertEqual(landed["moves"][0]["txHash"], "0xabc")
        self.assertIn("deliveredAt", landed["moves"][0])
        ondo.transit_update(DUTY, rec["ref"], deliveredAt=time.time() - venue.DELIVERED_KEEP_S - 1)
        self.assertEqual(self.cli("precheck")[1]["moves"], [])

    def test_a_deposit_keeps_its_id_from_pending_to_delivered_and_carries_its_trade(self):
        self.account()
        ondo.transit_add(DUTY, "deposit", ondo.D("20"), "d1", tradeId="t-77")
        self.fake.deposits = [{"size": "19.9", "status": "pending", "time": int(time.time() * 1000)}]
        pending = self.cli("precheck")[1]["moves"]
        self.assertEqual([(m["dir"], m["usd"], m["tradeId"], "deliveredAt" in m) for m in pending],
                         [("in", 20.0, "t-77", False)])
        self.fake.deposits[0]["status"] = "confirmed"
        got = self.cli("precheck")[1]
        self.assertEqual(([m["id"] for m in got["moves"]], "deliveredAt" in got["moves"][0], got["inTransitUsd"]),
                         ([pending[0]["id"]], True, 0))

    def test_a_deposit_credited_before_it_was_seen_pending_is_listed_delivered(self):
        self.account()
        ondo.transit_add(DUTY, "deposit", ondo.D("20"), "d1")
        self.fake.deposits = [{"size": "20", "status": "confirmed", "time": int(time.time() * 1000), "txid": "0xd"}]
        got = self.cli("precheck")[1]
        self.assertEqual([(m["dir"], m["usd"], m["txHash"], "deliveredAt" in m) for m in got["moves"]],
                         [("in", 20.0, "0xd", True)])
        self.assertEqual(got["inTransitUsd"], 0)
        self.fake.deposits.append({"size": "5", "status": "confirmed", "time": int(time.time() * 1000), "txid": "0xe"})
        self.assertEqual(len(self.cli("precheck")[1]["moves"]), 2)
        self.fake.deposits[1]["time"] = int((time.time() - 3600) * 1000)
        self.assertEqual(len(self.cli("precheck")[1]["moves"]), 1)

    def test_a_duty_wallet_s_own_send_carries_the_wallet_read_before_it(self):
        self.account()
        wallet = {"walletId": "w1", "readAt": time.time() - 5,
                  "balances": [{"symbol": "USDC", "chainId": 1, "amount": "12.345678"}]}
        ondo.transit_add(DUTY, "deposit", ondo.D("10"), "d1",
                         wallet={"balance": float(ondo._usdc_held(wallet, 1)), "at": wallet["readAt"]})
        move = self.cli("precheck")[1]["moves"][0]
        self.assertEqual((move["dir"], move["wallet"]["balance"], move["wallet"]["chainId"]), ("in", 12.345678, 1))
        self.assertNotIn("tradeId", move)

    def test_the_deposit_address_is_given_once_planned(self):
        self.account()
        self.assertNotIn("depositTo", self.cli("precheck")[1])
        ondo._note_deposit_to(DUTY, 1, "0x" + "ab" * 20)
        ondo._note_deposit_to(DUTY, 1, "0x" + "ab" * 20)
        got = self.cli("precheck")[1]
        self.assertEqual(got["depositTo"], [{"chainId": 1, "address": "0x" + "ab" * 20}])
        self.assertEqual(venue.close_out(DUTY, venue.portfolio.session_fetch(DUTY))["depositTo"], got["depositTo"])

    def test_a_rejected_withdrawal_leaves_no_record(self):
        self.account()
        self.cash("50")
        real = self.fake

        def refuse(method, path, body=None, *a, **k):
            if path == "/v1/withdraw":
                raise ondo.ApiError("insufficient_funds", "no", 400)
            return real(method, path, body, *a, **k)
        ondo._http = refuse
        self.cli("withdraw", "--cash")
        self.assertEqual(ondo.transit_records(DUTY), [])

    def test_the_status_for_the_key_settles_a_record_the_list_does_not_show(self):
        self.account()
        self.sent(id=None)
        self.fake.withdrawals["k:withdraw"] = {"withdrawal_id": "w9", "withdrawal_status": "pending"}
        self.assertEqual(self.cli("precheck")[1]["inTransitUsd"], 40.0)
        self.fake.withdrawals["k:withdraw"] = {"withdrawal_id": "w9", "withdrawal_status": "complete"}
        self.assertEqual(self.cli("precheck")[1]["inTransitUsd"], 0.0)

    def test_a_failed_or_overdue_transfer_is_unreadable_never_zero(self):
        self.account()
        self.sent()
        self.fake.withdrawals["k:withdraw"] = {"withdrawal_id": "w9", "withdrawal_status": "failure"}
        _, got = self.cli("precheck")
        self.assertEqual(got["readable"], False)
        self.assertIn("$40.00", got["reason"])
        self.assertIn("failed", got["reason"])
        self.fake.withdrawals["k:withdraw"] = {"withdrawal_id": "w9", "withdrawal_status": "pending"}
        ondo.transit_update(DUTY, "k:withdraw", at=time.time() - 3 * 3600)
        _, got = self.cli("precheck")
        self.assertEqual(got["readable"], False)
        self.assertIn("2 hours", got["reason"])

    def test_a_withdrawal_ondo_never_heard_of_is_dropped_only_once_it_is_old(self):
        self.account()
        self.sent(ago=60)
        self.assertEqual(self.cli("precheck")[1]["inTransitUsd"], 40.0)
        ondo.transit_update(DUTY, "k:withdraw", at=time.time() - 1800)
        self.assertEqual(self.cli("precheck")[1]["inTransitUsd"], 0.0)

    def test_a_deposit_is_settled_by_one_credited_row_and_a_row_proves_one_record(self):
        self.account()
        self.sent("20", "d1", kind="deposit")
        self.sent("20", "d2", kind="deposit")
        now_ms = int(time.time() * 1000)
        self.fake.deposits = [{"size": "19.9", "status": "confirmed", "time": now_ms}]
        _, got = self.cli("precheck")
        self.assertEqual((got["readable"], got["inTransitUsd"]), (True, 20.0))
        self.fake.deposits.append({"size": "19.9", "status": "confirmed", "time": now_ms})
        self.assertEqual(self.cli("precheck")[1]["inTransitUsd"], 0.0)

    def test_a_pending_row_with_a_record_counts_once(self):
        self.account()
        self.sent("20", "d1", kind="deposit")
        self.fake.deposits = [{"size": "19.9", "status": "pending", "time": int(time.time() * 1000)}]
        self.assertEqual(self.cli("precheck")[1]["inTransitUsd"], 20.0)

    def test_an_overdue_deposit_and_a_missing_sign_in_with_records_are_unreadable(self):
        self.account()
        self.sent("20", "d1", ago=3 * 3600, kind="deposit")
        self.assertEqual(self.cli("precheck")[1]["readable"], False)
        ondo._SESSIONS.clear()
        self.vault.items.clear()
        _, got = self.cli("precheck")
        self.assertEqual(got["readable"], False)
        self.assertIn("NO_CREDENTIAL", got["reason"])

    def test_a_wait_that_times_out_without_a_deposit_drops_its_record(self):
        self.account()
        ondo.transit_add(DUTY, "deposit", ondo.D("20"), "wait:x.json", source="wait")
        clock = [1000.0]
        got = ondo.wait_deposit(DUTY, "20", 30, every=15, now=lambda: clock[0],
                                sleep=lambda s: clock.__setitem__(0, clock[0] + s))
        self.assertEqual(got["status"], "timeout")
        self.assertEqual(ondo.transit_records(DUTY), [])


class WithdrawTest(VenueTest):
    def test_the_close_carries_a_bound_at_the_most_the_rule_allows(self):
        self.account()
        self.cash("50")
        self.position()
        self.cli("withdraw", "--all")
        close = next(b for _, p, b in self.fake.calls if p == "/v1/perps/orders" and b)
        self.assertEqual((close["timeInForce"], close["reduceOnly"], float(close["price"])), ("IOC", True, 90.0))

    def test_a_position_the_book_cannot_close_fairly_is_kept_and_the_cash_waits(self):
        self.account()
        self.cash("250")
        self.position()
        self.fake.depth = {"asks": [["100", "5"]], "bids": [["60", "5"]]}
        _, got = self.cli("withdraw", "--all")
        self.assertEqual([(r["key"], r["reason"]) for r in got["kept"]], [("NVDA-USD.P", "price_too_far")])
        self.assertEqual([b for _, p, b in self.fake.calls if p == "/v1/perps/orders" and b], [])
        self.assertEqual(self.fake.posts("/v1/withdraw"), [])
        self.assertEqual([(r["key"], r["title"], r["valueUsd"]) for r in got["pending"]],
                         [("cash", venue.CASH_ONCE_TITLE, 249.0)])
        self.fake.depth = {"asks": [["100", "5"]], "bids": []}
        _, got = self.cli("withdraw", "--all")
        self.assertEqual([r["reason"] for r in got["kept"]], ["no_counterparty"])

    def test_a_partial_fill_reports_the_closed_part_moved_and_the_rest_kept(self):
        self.account()
        self.cash("250")
        self.position()
        real = ondo.close_position
        ondo.close_position = lambda *a, **k: {"filledSize": 3, "stillOpen": 2}
        self.addCleanup(lambda: setattr(ondo, "close_position", real))
        _, got = self.cli("withdraw", "--all")
        self.assertEqual([(r["key"], r["valueUsd"]) for r in got["moved"]], [("NVDA-USD.P", 60.0)])
        self.assertEqual([(r["key"], r["valueUsd"], r["reason"]) for r in got["kept"]],
                         [("NVDA-USD.P", 40.0, "price_too_far")])
        self.assertEqual(self.fake.posts("/v1/withdraw"), [])

    def test_the_bound_rounds_the_strict_way(self):
        self.account()
        self.cash("50")
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "long", "netQuantity": "5", "usedMargin": "100",
                                "markPrice": "100.007"}]
        self.cli("withdraw", "--all")
        close = next(b for _, p, b in self.fake.calls if p == "/v1/perps/orders" and b)
        step = ondo.D(ondo._pair("NVDA")["quoteIncrement"])
        self.assertEqual(ondo.D(close["price"]), ondo._ceil(ondo.D(str(100.007 - 10.0007)), step))

    def test_nothing_is_withdrawn_while_a_close_is_still_pending(self):
        self.account()
        self.cash("250")
        self.position()
        ticks = iter([0, 1000, 1000, 1000, 1000])
        got = venue.withdraw(DUTY, True, now=lambda: next(ticks, 1000))
        self.assertEqual([r["key"] for r in got["pending"]], ["NVDA-USD.P"])
        self.assertEqual(self.fake.posts("/v1/withdraw"), [])


    def test_all_cancels_orders_closes_positions_and_sends_the_cash_to_the_wallet(self):
        self.account()
        self.cash("250")
        self.position()
        self.resting()
        code, got = self.cli("withdraw", "--all")
        self.assertEqual((code, got["venue"], got["mode"], got["kept"]), (0, "ondoperps-xyz", "all", []))
        self.assertEqual(self.fake.orders["rest"]["status"], "canceled")
        close = next(b for _, p, b in self.fake.calls if p == "/v1/perps/orders" and b)
        self.assertEqual((close["side"], close["size"], close["reduceOnly"]), ("sell", "5", True))
        sent = self.fake.posts("/v1/withdraw")[0][2]
        self.assertEqual((sent["amount"], sent["address"].lower(), sent["network"]), ("249", DUTY, "ethereum"))
        # Everything at Ondo is on the duty's key; the session only adds the withdrawal address.
        on = {a for c, a in zip(self.fake.calls, self.fake.auth) if "address_book/" not in c[1]} - {None}
        self.assertEqual((on, self.fake.posts("/v1/api_keys")), ({"api-key"}, []))
        self.assertEqual([(r["key"], r["valueUsd"]) for r in got["moved"]], [("NVDA-USD.P", 100.0), ("cash", 249.0)])
        self.assertEqual((got["pending"], got["empty"], got["withdrawalSent"]), ([], True, 249.0))

    def test_the_cash_goes_to_the_last_usdc_unit_and_leaves_no_dust(self):
        self.account()
        self.cash("9.825888")
        _, got = self.cli("withdraw", "--cash")
        self.assertEqual(self.fake.posts("/v1/withdraw")[0][2]["amount"], "8.825888")
        self.assertEqual([(r["key"], r["valueUsd"], r["txHash"]) for r in got["moved"]], [("cash", 8.825888, None)])

    def test_a_teardown_with_no_key_that_can_withdraw_does_nothing_at_ondo(self):
        # A teardown cannot keep a new key, and nothing is done at Ondo on the session.
        self.account(apiKey={"keyId": "old", "secret": "s"})
        self.fake.key_scopes["old"] = ["trade"]
        self.cash("50")
        self.position()
        code, got = self.cli("withdraw", "--all")
        self.assertEqual((code, got), (1, None))
        self.assertEqual([c for c in self.fake.calls if c[1].startswith(("/v1/perps", "/v1/withdraw", "/v1/account"))], [])
        self.assertEqual((self.fake.posts("/v1/api_keys"), self.fake.deleted_keys), ([], []))

    def test_the_duty_wallet_signs_by_itself_and_only_ondo_s_own_messages(self):
        self.account()
        self.cash("50")
        self.cli("withdraw", "--cash")
        signed = [c for c in self.butler.calls if c[:3] == ["acp", "wallet", "sign-message"]]
        self.assertEqual(len(signed), 1)
        self.assertIn("--auto-execute", signed[0])
        self.assertEqual(self.fake.signer, DUTY)
        self.assertEqual(self.butler.cards, {})

    def test_a_lapsed_session_is_signed_in_again_without_writing_the_vault(self):
        self.account(expirationSecs=1)
        self.cash("50")
        self.fake.address_book.append({"withdrawalAddress": ondo.checksum(DUTY)})
        frozen = json.dumps(self.vault.items, sort_keys=True)
        real = self.vault

        def read_only(cmd, owner, *args, send=None):
            if cmd == "set":
                raise ondo.Refused("Butler's vault could not be used (vault_forbidden)")
            return real(cmd, owner, *args, send=send)
        ondo._vault = read_only
        _, got = self.cli("withdraw", "--all")
        self.assertEqual([r["key"] for r in got["moved"]], ["cash"])
        self.assertEqual(json.dumps(self.vault.items, sort_keys=True), frozen)
        # A key made here could not be kept, so none is made, and the vault's own key stays at Ondo.
        self.assertEqual((self.fake.posts("/v1/api_keys"), self.fake.deleted_keys), ([], []))

    def test_cash_keeps_positions_open(self):
        self.account()
        self.cash("50")
        self.position()
        _, got = self.cli("withdraw", "--cash")
        self.assertEqual([(r["key"], r["reason"]) for r in got["kept"]], [("NVDA-USD.P", "position_kept")])
        self.assertEqual([b for _, p, b in self.fake.calls if p == "/v1/perps/orders" and b], [])

    def test_a_wallet_that_does_not_sign_by_itself_moves_nothing(self):
        self.account()
        self.cash("50")
        self.butler.auto = False
        _, got = self.cli("withdraw", "--all")
        self.assertEqual([(r["key"], r["reason"]) for r in got["kept"]], [("cash", "refused")])
        self.assertEqual(self.fake.posts("/v1/withdraw"), [])

    def test_nothing_there_and_dust_do_nothing(self):
        _, got = self.cli("withdraw", "--all")
        self.assertEqual((got["moved"], got["pending"], got["kept"], self.fake.calls), ([], [], [], []))
        ondo._SESSIONS.clear()
        self.account()
        self.cash("0.60")
        _, got = self.cli("withdraw", "--all")
        self.assertEqual([(r["key"], r["reason"]) for r in got["kept"]], [("dust", "below_minimum")])
        self.assertEqual(self.fake.posts("/v1/withdraw"), [])

    def test_it_runs_only_for_the_wallet_the_butler_pinned(self):
        os.environ["BEVO_SIGNER_ADDRESS"] = rig.OWNER
        self.account()
        self.cash("50")
        code, got = self.cli("withdraw", "--all")
        self.assertEqual((code, got, self.fake.calls), (1, None, []))
        del os.environ["BEVO_SIGNER_ADDRESS"]
        self.assertEqual(self.cli("withdraw", "--all")[0], 1)

    def test_a_failure_midway_is_not_the_contract_s_shape(self):
        self.account()
        self.cash("50")
        ondo._http = lambda *a, **k: (_ for _ in ()).throw(ondo.Refused("cannot reach Ondo Perps"))
        self.assertEqual(self.cli("withdraw", "--all"), (1, None))


class IdempotencyKeyTest(VenueTest):
    KEY = "copyexit:3f1c2a"

    def keyed(self, *argv, key=KEY):
        return self.cli("withdraw", *argv, "--idempotency-key", key)

    def test_a_key_that_is_not_the_standard_s_shape_is_refused_before_anything_is_read(self):
        self.account()
        self.cash("50")
        for bad in ("has space", "a" * 97, "x/y", ""):
            self.assertEqual(self.keyed("--all", key=bad), (1, None), bad)
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(self.cli("withdraw", "--all", "--idempotency-key")[0], 1)
        self.assertEqual(self.keyed("--all", key="a" * 96)[0], 0)

    def label(self, part, n):
        # A copy Stop's labels start with the exit label bevo-server sanctions: `cp-` + sha256(key)[:20].
        base = "cp-" + hashlib.sha256(self.KEY.encode()).hexdigest()[:20]
        return ondo._client_id(f"{base}-{part}-{n}")

    def closes(self):
        return [b for _, p, b in self.fake.calls if p == "/v1/perps/orders" and b]

    def earlier_close(self, n, filled, status):
        label = self.label("NVDA-USD.P", n)
        self.fake.orders[label] = {"orderId": f"e{n}", "market": "NVDA-USD.P", "side": "sell", "type": "limit",
                                   "size": "5", "filledSize": filled, "status": status, "clientOrderId": label}

    def test_every_label_derives_from_the_key(self):
        self.account()
        self.cash("250")
        self.position()
        code, got = self.keyed("--all")
        self.assertEqual(code, 0)
        self.assertEqual(self.closes()[0]["clientOrderId"], self.label("NVDA-USD.P", 1))
        sent = self.fake.posts("/v1/withdraw")[0][2]
        self.assertEqual(sent["customer_withdrawal_id"], self.label("withdraw", 1))
        self.assertEqual(ondo._client_id(venue._label(self.KEY, 1, "cancel")), self.label("cancel", 1))
        self.assertEqual(venue._label("dutydelete:9", 1, "cancel"), "dutydelete:9-cancel-1")
        self.assertEqual(venue._label(None, 7, "cancel"), "teardown-7-cancel")
        self.assertEqual((got["empty"], got["withdrawalSent"]), (True, 249.0))

    def test_a_long_key_still_gives_stable_labels_ondo_takes(self):
        key = "k" * 96
        one, two = venue._label(key, 1, "NVDA-USD.P", 3), venue._label(key, 2, "NVDA-USD.P", 3)
        self.assertEqual(one, two)
        self.assertTrue(one.endswith("-NVDA-USD.P-3"))
        self.assertLessEqual(len(one), venue.LABEL_MAX)
        self.assertEqual(ondo._client_id(one), one.replace(".", "_"))
        self.assertNotEqual(venue._label(key, 1, "withdraw"), venue._label("j" * 96, 1, "withdraw"))

    def test_a_partial_close_then_a_re_run_closes_the_rest_under_the_next_label(self):
        self.account()
        self.cash("250")
        self.fake.positions = [{"market": "NVDA-USD.P", "direction": "long", "netQuantity": "2", "usedMargin": "40"}]
        self.earlier_close(1, "3", "canceled")
        self.keyed("--all")
        close = self.closes()[0]
        self.assertEqual((close["clientOrderId"], close["size"]), (self.label("NVDA-USD.P", 2), "2"))

    def test_an_unfilled_close_is_retried_under_the_next_label(self):
        self.account()
        self.cash("250")
        self.position()
        self.earlier_close(1, "0", "canceled")
        self.earlier_close(2, "0", "canceled")
        self.keyed("--all")
        self.assertEqual([c["clientOrderId"] for c in self.closes()], [self.label("NVDA-USD.P", 3)])

    def test_a_close_still_live_at_ondo_is_waited_for_not_sent_again(self):
        self.account()
        self.cash("250")
        self.position()
        self.earlier_close(1, "0", "pending")
        _, got = self.keyed("--all")
        self.assertEqual(self.closes(), [])
        self.assertEqual([(r["key"], r["reason"]) for r in got["kept"]], [("NVDA-USD.P", "close_failed")])
        self.assertEqual((got["empty"], self.fake.posts("/v1/withdraw")), (False, []))

    def test_closes_stop_after_the_cap(self):
        self.account()
        self.cash("250")
        self.position()
        for n in range(1, venue.ATTEMPTS_MAX + 1):
            self.earlier_close(n, "0", "canceled")
        _, got = self.keyed("--all")
        self.assertEqual(self.closes(), [])
        self.assertEqual([r["reason"] for r in got["kept"]], ["close_failed"])

    def test_a_full_fill_then_a_re_run_sends_nothing_while_the_withdrawal_is_open(self):
        self.account()
        self.cash("250")
        self.position()
        _, first = self.keyed("--all")
        self.assertEqual((first["empty"], first["withdrawalSent"]), (True, 249.0))
        self.fake.positions = []
        self.fake.calls.clear()
        _, again = self.keyed("--all")
        self.assertEqual((self.closes(), self.fake.posts("/v1/withdraw")), ([], []))
        self.assertEqual([(r["key"], r["title"]) for r in again["pending"]], [("cash", venue.WAIT_TITLE)])
        self.assertEqual((again["empty"], again["withdrawalSent"]), (False, 249.0))
        self.cash("0.5")
        _, last = self.keyed("--all")
        self.assertEqual((last["empty"], last["withdrawalSent"]), (True, 249.0))
        self.assertEqual(self.fake.posts("/v1/withdraw"), [])

    def test_a_failed_withdrawal_then_a_re_run_withdraws_under_the_next_label(self):
        self.account()
        self.cash("250")
        self.keyed("--cash")
        self.fake.withdrawals[self.label("withdraw", 1)]["withdrawal_status"] = "failure"
        _, got = self.keyed("--cash")
        sent = [b["customer_withdrawal_id"] for _, _, b in self.fake.posts("/v1/withdraw")]
        self.assertEqual(sent, [self.label("withdraw", 1), self.label("withdraw", 2)])
        self.assertEqual((got["empty"], got["withdrawalSent"]), (True, 249.0))

    def test_new_cash_after_a_completed_withdrawal_leaves_too_and_the_sum_carries_both(self):
        self.account()
        self.cash("250")
        self.fake.withdrawals[self.label("withdraw", 1)] = {"withdrawal_id": "w7", "withdrawal_status": "complete"}
        self.fake.withdrawal_rows = [{"withdrawal_id": "w7", "size": "120.5", "status": "WITHDRAWAL_SUCCESS"}]
        _, got = self.keyed("--cash")
        sent = [b["customer_withdrawal_id"] for _, _, b in self.fake.posts("/v1/withdraw")]
        self.assertEqual(sent, [self.label("withdraw", 2)])
        self.assertEqual(got["withdrawalSent"], 369.5)

    def test_any_withdrawal_ondo_still_lists_open_holds_the_cash(self):
        self.account()
        self.cash("250")
        self.fake.withdrawal_rows = [{"withdrawal_id": "w3", "size": "10", "status": "WITHDRAWAL_PENDING"}]
        _, got = self.keyed("--cash")
        self.assertEqual(self.fake.posts("/v1/withdraw"), [])
        self.assertEqual(([r["key"] for r in got["pending"]], got["empty"]), (["cash"], False))


class EmptyAndSentTest(VenueTest):
    def test_nothing_there_is_empty_and_sent_nothing(self):
        _, got = self.cli("withdraw", "--all")
        self.assertEqual((got["empty"], got["withdrawalSent"]), (True, 0.0))
        self.assertNotIn("holdUntil", got)

    def test_dust_under_the_fee_is_empty_with_a_below_minimum_row(self):
        self.account()
        self.cash("0.60")
        _, got = self.cli("withdraw", "--all")
        self.assertEqual((got["empty"], got["withdrawalSent"]), (True, 0.0))
        self.assertEqual([r["reason"] for r in got["kept"]], ["below_minimum"])

    def test_anything_kept_or_pending_is_never_empty(self):
        self.account()
        self.cash("50")
        self.position()
        _, got = self.cli("withdraw", "--cash")
        self.assertEqual((got["empty"], [r["reason"] for r in got["kept"]]), (False, ["position_kept"]))
        self.fake.depth = {"asks": [["100", "5"]], "bids": [["60", "5"]]}
        _, got = self.cli("withdraw", "--all")
        self.assertEqual((got["empty"], [r["key"] for r in got["pending"]]), (False, ["cash"]))
        self.butler.auto = False
        self.fake.positions = []
        _, got = self.cli("withdraw", "--cash")
        self.assertEqual((got["empty"], got["withdrawalSent"]), (False, 0.0))

    def test_without_a_key_withdrawal_sent_is_this_run_s_own(self):
        self.account()
        self.cash("50")
        _, got = self.cli("withdraw", "--cash")
        self.assertEqual(got["withdrawalSent"], 49.0)

    def test_an_accepted_withdrawal_counts_as_gone(self):
        self.account()
        self.cash("50")
        _, got = self.cli("withdraw", "--cash")
        self.assertEqual([(r["key"], r["txHash"]) for r in got["moved"]], [("cash", None)])
        self.assertEqual((got["pending"], got["empty"]), ([], True))

    def test_a_sent_withdrawal_with_a_hash_is_moved_and_empty(self):
        self.account()
        self.cash("50")
        real = ondo.withdraw
        ondo.withdraw = lambda *a, **k: {"withdrawalId": "w1", "txid": "0xabc"}
        self.addCleanup(lambda: setattr(ondo, "withdraw", real))
        _, got = self.cli("withdraw", "--all")
        self.assertEqual([(r["key"], r["txHash"]) for r in got["moved"]], [("cash", "0xabc")])
        self.assertEqual((got["empty"], got["withdrawalSent"]), (True, 49.0))

    def test_a_solana_wallet_answers_empty(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            venue.main(["withdraw", "--all", "--walletid", "w2", "--address",
                        "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU", "--json"])
        got = json.loads(out.getvalue())
        self.assertEqual((got["empty"], got["withdrawalSent"]), (True, 0))


class WithdrawalStatusTest(VenueTest):
    def test_a_status_ondo_cannot_answer_makes_the_venue_unreadable_not_still_moving(self):
        self.account()
        ondo.transit_add(DUTY, "withdrawal", ondo.D("40"), "k:withdraw")
        real = self.fake

        def down(method, path, body=None, *a, **k):
            if path == "/v1/get_withdrawal_status":
                raise ondo.ApiError("internal", "boom", 503)
            return real(method, path, body, *a, **k)
        ondo._http = down
        _, got = self.cli("precheck")
        self.assertEqual(got["readable"], False)
        self.assertEqual(got["inTransitUsd"], 0)


class LinkInstall(unittest.TestCase):
    NAMED = __import__("re").compile(r"(references/[\w./-]+\.md|scripts/[\w./-]+\.(?:md|py|mjs))")

    def test_every_script_is_named_where_a_link_install_finds_it(self):
        root = HERE.parent
        seen, queue = set(), ["SKILL.md"]
        while queue:
            path = queue.pop()
            if path in seen or not (root / path).is_file():
                continue
            seen.add(path)
            if path.endswith(".md"):
                queue.extend(self.NAMED.findall((root / path).read_text()))
        scripts = {"scripts/" + p.name for p in (root / "scripts").iterdir()
                   if p.suffix in (".py", ".mjs") and not p.name.startswith("_")}
        self.assertEqual(sorted(scripts - seen), [])


if __name__ == "__main__":
    unittest.main()

