"""`scripts/venue.py`: what a duty wallet holds at Ondo, and closing it out."""
import contextlib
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
           "ADDRESS_PENDING_FILE", "MARKETS_FILE", "LOCK_FILE", "RATE_FILE", "WITHDRAWALS_FILE")


class Exchange(rig.FakeOndo):
    def __init__(self, mod):
        super().__init__(mod)
        self.deposits = []
        self.withdrawal_rows = []
        self.balance = {**self.balance, "marginBalance": "0", "walletBalance": "0", "availableMargin": "0",
                        "withdrawableMargin": "0"}

    def __call__(self, method, path, body=None, token=None, api_key=None, timeout=20):
        if path == "/v1/wallet/deposits":
            return self.deposits
        if path == "/v1/wallet/withdrawals":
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
                     "WITHDRAWALS_FILE"):
            setattr(ondo, name, os.path.join(self.tmp.name, os.path.basename(getattr(ondo, name))))
        ondo.HOME = ondo.SCRATCH_DIR = self.tmp.name
        ondo._SESSIONS.clear()
        ondo._SIGNER.clear()
        self.fake = Exchange(ondo)
        self.vault = rig.dev.LocalVault()
        self.butler = rig.dev.FakeButler(ondo, DUTY_KEY)
        self.butler.auto = True
        ondo._http, ondo._vault, ondo._butler = self.fake, self.vault, self.butler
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
        self.assertEqual((code, got["venue"], self.empty(got)), (0, "ondo-perps", True))
        self.assertEqual(self.fake.calls, [])

    def test_it_lists_what_the_account_holds_and_changes_nothing(self):
        self.account()
        self.cash("250")
        self.position()
        self.resting()
        self.fake.deposits = [{"size": "40", "status": "pending"}, {"size": "10", "status": "complete"}]
        _, got = self.cli("precheck")
        self.assertEqual((got["readable"], got["freeUsd"], got["inTransitUsd"]), (True, 249.0, 40.0))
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


class WithdrawTest(VenueTest):
    def test_all_cancels_orders_closes_positions_and_sends_the_cash_to_the_wallet(self):
        self.account()
        self.cash("250")
        self.position()
        self.resting()
        code, got = self.cli("withdraw", "--all")
        self.assertEqual((code, got["venue"], got["mode"], got["kept"]), (0, "ondo-perps", "all", []))
        self.assertEqual(self.fake.orders["rest"]["status"], "canceled")
        close = next(b for _, p, b in self.fake.calls if p == "/v1/perps/orders" and b)
        self.assertEqual((close["side"], close["size"], close["reduceOnly"]), ("sell", "5", True))
        sent = self.fake.posts("/v1/withdraw")[0][2]
        self.assertEqual((sent["amount"], sent["address"].lower(), sent["network"]), ("249", DUTY, "ethereum"))
        # Everything at Ondo is on the duty's key; the session only adds the withdrawal address.
        on = {a for c, a in zip(self.fake.calls, self.fake.auth) if "address_book/" not in c[1]} - {None}
        self.assertEqual((on, self.fake.posts("/v1/api_keys")), ({"api-key"}, []))
        self.assertEqual([r["key"] for r in got["moved"]], ["NVDA-USD.P"])
        self.assertEqual([(r["key"], r["valueUsd"]) for r in got["pending"]], [("cash", 249.0)])

    def test_the_cash_goes_to_the_last_usdc_unit_and_leaves_no_dust(self):
        self.account()
        self.cash("9.825888")
        _, got = self.cli("withdraw", "--cash")
        self.assertEqual(self.fake.posts("/v1/withdraw")[0][2]["amount"], "8.825888")
        self.assertEqual([(r["key"], r["valueUsd"]) for r in got["pending"]], [("cash", 8.825888)])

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
        self.assertEqual([r["key"] for r in got["pending"]], ["cash"])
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


if __name__ == "__main__":
    unittest.main()
