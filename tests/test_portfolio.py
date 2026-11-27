"""`scripts/portfolio.py`: Ondo's reads as `portfolio/v1`, with no network."""
import contextlib
import io
import json
import pathlib
import sys
import time
import unittest

SCRIPTS = pathlib.Path(__file__).resolve().parents[1] / "scripts"
sys.dont_write_bytecode = True
sys.path.insert(0, str(SCRIPTS))
import ondo  # noqa: E402
import portfolio  # noqa: E402

WALLET = "0x" + "11" * 20
BALANCE = {"marginBalance": "152.4", "availableMargin": "101.25", "walletBalance": "150"}
POSITION = {"market": "NVDA-USD.P", "direction": "short", "netQuantity": "-3", "averageEntryPrice": "100",
            "markPrice": "99.2", "notionalValue": "297.6", "usedMargin": "59.52", "leverage": "5",
            "unrealizedPnl": "2.4", "liquidationPrice": "131.8", "stopLossTriggerPrice": "110"}
ORDERS = [{"orderId": "o1", "market": "NVDA-USD.P", "side": "buy", "type": "limit", "price": "90", "size": "2",
           "filledSize": "0.5", "createdAt": 1795000000000},
          {"orderId": "o2", "market": "NVDA-USD.P", "side": "buy", "type": "market", "size": "3",
           "triggerPrice": "110", "stopOrderType": "STOP_LOSS", "createdAt": "2026-11-26T04:21:00Z"}]


def vault(session, state="ok"):
    return lambda cmd, owner, *args, send=None: {"ok": True, "session": session, "state": state}


def ondo_api(answers):
    """Ondo's reads by path; an exception instance is raised in place of an answer."""
    seen = []

    def http(method, path, timeout=None, **auth):
        seen.append((path, sorted(auth)))
        answer = answers(path, auth) if callable(answers) else answers.get(path.split("?")[0], [])
        if isinstance(answer, Exception):
            raise answer
        return answer
    http.seen = seen
    return http


LIVE = {"termsAccepted": True, "token": "jwt", "expirationSecs": time.time() + 3600,
        "apiKey": {"keyId": "k", "secret": "s"}}


class ToPortfolioTest(unittest.TestCase):
    def test_the_account_maps_to_portfolio_v1(self):
        out = portfolio.to_portfolio(WALLET, BALANCE, [POSITION], ORDERS, as_of="2026-11-26T05:00:00Z")
        self.assertEqual(set(out), {"wallet", "asOf", "currency", "valueUsd", "availableUsd", "positions", "orders"})
        self.assertEqual((out["wallet"], out["currency"], out["valueUsd"], out["availableUsd"]),
                         (WALLET, "USD", 152.4, 101.25))
        position = out["positions"][0]
        self.assertEqual({k: position[k] for k in ("id", "market", "outcome", "side", "size", "unit", "entryPrice",
                                                   "markPrice", "valueUsd", "pnlUsd")},
                         {"id": "NVDA-USD.P", "market": "NVDA-USD.P", "outcome": None, "side": "short", "size": 3.0,
                          "unit": "NVDA", "entryPrice": 100.0, "markPrice": 99.2, "valueUsd": 297.6, "pnlUsd": 2.4})
        self.assertEqual(position["details"], [{"label": "Leverage", "value": "5"},
                                               {"label": "Margin (USD)", "value": "59.52"},
                                               {"label": "Liquidation price", "value": "131.8"},
                                               {"label": "Stop loss", "value": "110"}])
        limit, stop = out["orders"]
        self.assertEqual(limit, {"id": "o1", "market": "NVDA-USD.P", "outcome": None, "side": "buy", "type": "limit",
                                 "price": 90.0, "size": 2.0, "unit": "NVDA", "filled": 0.5, "reservedUsd": None,
                                 "placedAt": "2026-11-18T11:06:40Z"})
        self.assertEqual((stop["type"], stop["price"], stop["placedAt"]), ("sl", 110.0, "2026-11-26T04:21:00Z"))

    def test_an_empty_account_is_zero_not_missing(self):
        out = portfolio.to_portfolio(WALLET, {"marginBalance": "0", "availableMargin": "0"}, [], [])
        self.assertEqual((out["valueUsd"], out["availableUsd"], out["positions"], out["orders"]), (0, 0.0, [], []))
        self.assertRegex(out["asOf"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_a_closed_position_and_rows_past_the_cap_are_left_out(self):
        flat = {**POSITION, "netQuantity": "0"}
        out = portfolio.to_portfolio(WALLET, BALANCE, [flat] + [POSITION] * 60, ORDERS * 40)
        self.assertEqual((len(out["positions"]), len(out["orders"])), (50, 50))

    def test_equity_below_zero_is_reported_as_zero(self):
        self.assertEqual(portfolio.to_portfolio(WALLET, {"marginBalance": "-4"}, [], [])["valueUsd"], 0)


class ReadTest(unittest.TestCase):
    def run_main(self, session, answers, argv=None, state="ok"):
        http = ondo_api(answers)
        real = portfolio.session_fetch
        portfolio.session_fetch = lambda address: real(address, vault(session, state), http)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                code = portfolio.main(argv if argv is not None else ["--walletid", "w1", "--address", WALLET])
        finally:
            portfolio.session_fetch = real
        self.assertEqual(code, 0)
        return json.loads(out.getvalue()), http

    def test_a_signed_in_wallet_is_read_under_its_session(self):
        got, http = self.run_main(LIVE, {"/v1/perps/balance": BALANCE, "/v1/perps/positions": [POSITION],
                                         "/v1/perps/orders": ORDERS[:1]})
        self.assertEqual((got["ok"], got["status"], got["data"]["valueUsd"]), (True, "done", 152.4))
        self.assertEqual(len(got["data"]["orders"]), 2)
        self.assertEqual({tuple(auth) for _, auth in http.seen}, {("token",)})

    def test_a_wallet_with_no_account_here_is_not_used(self):
        got, http = self.run_main({}, {})
        self.assertEqual(got, {"ok": True, "status": "not_used"})
        self.assertEqual(http.seen, [])

    def test_a_lapsed_session_reads_on_the_trade_only_key(self):
        got, http = self.run_main({**LIVE, "expirationSecs": 1}, {"/v1/perps/balance": BALANCE})
        self.assertEqual(got["status"], "done")
        self.assertEqual({tuple(auth) for _, auth in http.seen}, {("api_key",)})

    def test_a_session_ondo_ended_early_falls_back_to_the_key(self):
        def answers(path, auth):
            return ondo.ApiError("unauthorized", "expired", 401) if "token" in auth else BALANCE if "balance" in path else []
        got, _ = self.run_main(LIVE, answers)
        self.assertEqual((got["status"], got["data"]["valueUsd"]), ("done", 152.4))

    def test_no_way_to_read_is_no_credential(self):
        for session, state in (({"termsAccepted": True}, "ok"), ({}, "pending")):
            got, _ = self.run_main(session, {}, state=state)
            self.assertEqual((got["ok"], got["error"]["code"]), (False, "NO_CREDENTIAL"))

    def test_ondo_s_refusals_map_to_the_contract_s_codes(self):
        for status, code in ((429, "RATE_LIMITED"), (503, "VENUE_DOWN"), (403, "CREDENTIAL_INVALID"), (400, "UNEXPECTED")):
            got, _ = self.run_main({**LIVE, "apiKey": None}, {"/v1/perps/balance": ondo.ApiError("x", "y", status)})
            self.assertEqual((got["ok"], got["status"], got["data"], got["error"]["code"]), (False, "error", None, code))
        got, _ = self.run_main(LIVE, {"/v1/perps/balance": ondo.Refused("cannot reach Ondo Perps")})
        self.assertEqual(got["error"]["code"], "VENUE_DOWN")

    def test_one_read_per_subcommand_and_bad_arguments(self):
        api = {"/v1/perps/balance": BALANCE, "/v1/perps/positions": [POSITION], "/v1/perps/orders": ORDERS[:1]}
        got, http = self.run_main(LIVE, api, ["positions", "--address", WALLET])
        self.assertEqual((list(got["data"]), [p for p, _ in http.seen]), (["positions"], ["/v1/perps/positions"]))
        got, _ = self.run_main(LIVE, api, ["balances", "--address", WALLET])
        self.assertEqual(got["data"], {"valueUsd": 152.4, "availableUsd": 101.25})
        got, _ = self.run_main(LIVE, api, ["orders", "--address", WALLET])
        self.assertEqual(len(got["data"]["orders"]), 2)
        for argv in ([], ["--address", "nope"], ["--address", WALLET, "--sign"]):
            got, _ = self.run_main(LIVE, api, argv)
            self.assertEqual(got["error"]["code"], "BAD_ARGS")


if __name__ == "__main__":
    unittest.main()
