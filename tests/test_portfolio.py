"""`scripts/portfolio.py`: Ondo's reads as `portfolio/v1`, with no network."""
import contextlib
import subprocess
import io
import os
import tempfile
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
import venue  # noqa: E402
from decimal import Decimal  # noqa: E402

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
        self.assertEqual(set(out), {"wallet", "asOf", "currency", "valueUsd", "availableUsd", "summary", "positions",
                                    "orders", "chain"})
        self.assertEqual(out["chain"], "ethereum")
        self.assertEqual((out["wallet"], out["currency"], out["valueUsd"], out["availableUsd"]),
                         (WALLET, "USD", 152.4, 101.25))
        position = out["positions"][0]
        self.assertEqual({k: position[k] for k in ("id", "market", "outcome", "side", "size", "unit", "entryPrice",
                                                   "markPrice", "valueUsd", "pnlUsd")},
                         {"id": "NVDA-USD.P", "market": "NVDA-USD.P", "outcome": None, "side": "short", "size": 3.0,
                          "unit": "NVDA", "entryPrice": 100.0, "markPrice": 99.2, "valueUsd": 61.92, "pnlUsd": 2.4})
        self.assertIsNone(position["openedAt"])
        self.assertEqual(position["details"], [{"label": "Position size (USD)", "value": "297.6"},
                                               {"label": "Leverage", "value": "5"},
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

    def lines(self, out):
        return {line["key"]: line["value"] for line in out["summary"]}

    def adds_up(self, out):
        return round(self.lines(out)["cash"] + sum(p["valueUsd"] for p in out["positions"]), 2)

    def test_the_account_adds_up_to_its_equity_with_a_leveraged_position(self):
        balance = {**BALANCE, "usedMargin": "59.52", "marginRatio": "0.0131"}
        out = portfolio.to_portfolio(WALLET, balance, [POSITION], [])
        lines = self.lines(out)
        self.assertEqual(out["positions"][0]["valueUsd"], 61.92)
        self.assertLess(out["positions"][0]["valueUsd"], float(POSITION["notionalValue"]))
        self.assertEqual(self.adds_up(out), out["valueUsd"])
        self.assertEqual((lines["cash"], lines["margin_used"], lines["maintenance_margin"]), (90.48, 59.52, 2.0))
        self.assertEqual(lines["available"], round(max(lines["cash"] - lines["maintenance_margin"], 0), 2))
        self.assertEqual([line["key"] for line in out["summary"]],
                         ["cash", "maintenance_margin", "margin_used", "available"])

    def test_ondo_s_own_maintenance_margin_wins_and_available_never_goes_below_zero(self):
        balance = {**BALANCE, "marginBalance": "70", "maintenanceMargin": "80", "marginRatio": "0.01"}
        out = portfolio.to_portfolio(WALLET, balance, [POSITION], [])
        lines = self.lines(out)
        self.assertEqual((lines["maintenance_margin"], lines["available"]), (80.0, 0))
        self.assertEqual(self.adds_up(out), 70.0)

    def test_a_loss_past_the_margin_scales_positions_like_the_close_out_and_still_adds_up(self):
        losing = {**POSITION, "unrealizedPnl": "-40", "usedMargin": "100"}
        other = {**POSITION, "market": "TSLA-USD.P", "usedMargin": "100", "unrealizedPnl": "0"}
        balance = {**BALANCE, "marginBalance": "100"}
        out = portfolio.to_portfolio(WALLET, balance, [losing, other], [])
        worth = [{"valueUsd": venue.position_worth(p)} for p in (losing, other)]
        free, values, _ = venue._entry(balance, {}, worth)
        self.assertEqual([p["valueUsd"] for p in out["positions"]], values)
        self.assertEqual(self.lines(out)["cash"], free)
        self.assertEqual(self.adds_up(out), 100.0)

    def test_dust_with_no_position_is_the_cash_line(self):
        out = portfolio.to_portfolio(WALLET, {"marginBalance": "0.8"}, [], [], account={"withdrawalFeeUSD": "1"})
        self.assertEqual((self.lines(out)["cash"], out["valueUsd"]), (0.8, 0.8))

    def test_a_positions_only_read_has_no_summary_and_values_each_position_by_its_equity(self):
        out = portfolio.to_portfolio(WALLET, {}, [POSITION], [])
        self.assertNotIn("summary", out)
        self.assertEqual(out["positions"][0]["valueUsd"], 61.92)


def fill(side, size, at, market="NVDA-USD.P"):
    return {"market": market, "side": side, "size": size, "time": at}


class OpenedTest(unittest.TestCase):
    def test_the_fill_that_opened_the_current_position_dates_it(self):
        fills = [fill("sell", "1", "2026-12-11T09:00:00Z"), fill("sell", "2", "2026-12-10T08:00:00.123456Z"),
                 fill("buy", "4", "2026-12-09T07:00:00Z"), fill("sell", "4", "2026-12-08T06:00:00Z")]
        self.assertEqual(portfolio.opened_from_fills(fills, "-3"), "2026-12-10T08:00:00.123456Z")

    def test_a_long_added_to_dates_from_its_first_buy(self):
        fills = [fill("buy", "2", "2026-12-12T00:00:00Z"), fill("buy", "1", "2026-12-11T00:00:00Z")]
        self.assertEqual(portfolio.opened_from_fills(fills, "3"), "2026-12-11T00:00:00Z")

    def test_a_flip_dates_from_the_fill_that_crossed_zero(self):
        fills = [fill("sell", "5", "2026-12-11T00:00:00Z"), fill("buy", "3", "2026-12-10T00:00:00Z")]
        self.assertEqual(portfolio.opened_from_fills(fills, "-2"), "2026-12-11T00:00:00Z")

    def test_an_opening_fill_past_the_page_or_a_bad_row_is_unknown(self):
        self.assertIsNone(portfolio.opened_from_fills([fill("buy", "1", "2026-12-11T00:00:00Z")], "3"))
        self.assertIsNone(portfolio.opened_from_fills([], "3"))
        self.assertIsNone(portfolio.opened_from_fills([fill("buy", "1", "2026-12-11T00:00:00Z")], "0"))
        self.assertIsNone(portfolio.opened_from_fills([{"side": "buy", "size": None}], "1"))

    def test_lookups_are_capped_skip_a_failed_read_and_stop_past_the_budget(self):
        positions = [{"market": f"M{i}-USD.P", "netQuantity": "1"} for i in range(8)]
        asked = []

        def fetch(path):
            asked.append(path)
            if "M1-" in path:
                raise portfolio.Failure("RATE_LIMITED", "busy")
            market = path.split("market=")[1].split("&")[0]
            return [fill("buy", "1", "2026-12-11T00:00:00Z", market), fill("buy", "1", "2020-01-01T00:00:00Z", "OTHER")]
        got = portfolio.get_opened(fetch, positions)
        self.assertEqual(len(asked), portfolio.OPENED_LOOKUPS)
        self.assertEqual(sorted(got), ["M0-USD.P", "M2-USD.P", "M3-USD.P", "M4-USD.P"])
        ticks = iter([0, 0, portfolio.OPENED_BUDGET_S + 1])
        asked.clear()
        portfolio.get_opened(fetch, positions, clock=lambda: next(ticks))
        self.assertEqual(len(asked), 1)


BOOK = ([(Decimal("99.9"), Decimal("50"))], [(Decimal("100.1"), Decimal("50"))])


class ReadTest(unittest.TestCase):
    def setUp(self):
        self.saved = (ondo._book, ondo._vault, ondo.TRANSIT_FILE, ondo.DEPOSIT_TO_FILE)
        ondo._book = lambda market: BOOK
        ondo._vault = vault({})
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        ondo.TRANSIT_FILE = os.path.join(self.tmp.name, "in-transit.json")
        ondo.DEPOSIT_TO_FILE = os.path.join(self.tmp.name, "deposit-to.json")
        self.addCleanup(lambda: (setattr(ondo, "_book", self.saved[0]), setattr(ondo, "_vault", self.saved[1]),
                                 setattr(ondo, "TRANSIT_FILE", self.saved[2]),
                                 setattr(ondo, "DEPOSIT_TO_FILE", self.saved[3])))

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

    def test_a_signed_in_wallet_is_read_on_its_api_key_even_while_the_session_lasts(self):
        got, http = self.run_main(LIVE, {"/v1/perps/balance": BALANCE, "/v1/perps/positions": [POSITION],
                                         "/v1/perps/orders": ORDERS[:1]})
        self.assertEqual((got["ok"], got["status"], got["data"]["valueUsd"]), (True, "done", 152.4))
        self.assertEqual(len(got["data"]["orders"]), 2)
        self.assertEqual({tuple(auth) for _, auth in http.seen}, {("api_key",)})

    def test_a_wallet_with_no_account_here_is_not_used(self):
        got, http = self.run_main({}, {})
        self.assertEqual(got, {"ok": True, "status": "not_used"})
        self.assertEqual(http.seen, [])

    def test_a_lapsed_session_reads_on_the_key_too(self):
        got, http = self.run_main({**LIVE, "expirationSecs": 1}, {"/v1/perps/balance": BALANCE})
        self.assertEqual(got["status"], "done")
        self.assertEqual({tuple(auth) for _, auth in http.seen}, {("api_key",)})

    def test_no_key_is_no_credential_even_with_a_live_session(self):
        for session, state in (({"termsAccepted": True}, "ok"), ({}, "pending"), ({**LIVE, "apiKey": None}, "ok")):
            got, _ = self.run_main(session, {}, state=state)
            self.assertEqual((got["ok"], got["error"]["code"]), (False, "NO_CREDENTIAL"))

    def test_ondo_s_refusals_map_to_the_contract_s_codes(self):
        for status, code in ((429, "RATE_LIMITED"), (503, "VENUE_DOWN"), (403, "CREDENTIAL_INVALID"), (400, "UNEXPECTED")):
            got, _ = self.run_main(LIVE, {"/v1/perps/balance": ondo.ApiError("x", "y", status)})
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

    def test_a_done_read_carries_the_close_out_view_and_narrow_reads_do_not(self):
        api = {"/v1/perps/balance": {**BALANCE, "withdrawableMargin": "101.25"}, "/v1/perps/positions": [POSITION],
               "/v1/perps/orders": ORDERS[:1], "/v1/account": {"withdrawalFeeUSD": "1"}}
        got, _ = self.run_main(LIVE, api)
        close = got["closeOut"]
        self.assertEqual((close["freeUsd"], close["inTransitUsd"], close["holdUntil"]), (90.48, 0, None))
        self.assertEqual(close["positions"][0]["valueUsd"], 61.92)
        self.assertAlmostEqual(close["freeUsd"] + sum(p["valueUsd"] for p in close["positions"]),
                               got["data"]["valueUsd"], places=6)
        data = got["data"]
        cash = next(line["value"] for line in data["summary"] if line["key"] == "cash")
        self.assertEqual((cash, [p["valueUsd"] for p in data["positions"]]),
                         (close["freeUsd"], [p["valueUsd"] for p in close["positions"]]))
        self.assertEqual((close["moves"], [s["key"] for s in close["steps"]]),
                         ([], ["cancel_orders", "close_positions", "withdraw"]))
        self.assertEqual((data["chain"], data["positions"][0]["openedAt"]), ("ethereum", None))
        row = close["positions"][0]
        self.assertEqual((row["key"], row["size"], row["fairPrice"], row["fairSource"], row["closePrice"],
                          row["entryPrice"], row["expiresAt"], row["closable"]),
                         ("NVDA-USD.P", -3.0, 99.2, "mark", 100.1, 100.0, None, True))
        self.assertEqual([o["key"] for o in close["orders"]], ["o1", "o1"])
        self.assertNotIn("closeOut", self.run_main(LIVE, api, ["balances", "--address", WALLET])[0])

    def test_a_done_read_dates_each_position_from_its_fills(self):
        fills = [fill("sell", "3", "2026-12-11T03:04:05Z"), fill("buy", "3", "2026-12-01T00:00:00Z")]
        api = {"/v1/perps/balance": BALANCE, "/v1/perps/positions": [POSITION], "/v1/perps/orders": [],
               "/v1/account": {}, "/v1/perps/fills": fills}
        got, http = self.run_main(LIVE, api)
        self.assertEqual(got["data"]["positions"][0]["openedAt"], "2026-12-11T03:04:05Z")
        self.assertIn("/v1/perps/fills?market=NVDA-USD.P&limit=100", [p for p, _ in http.seen])
        self.assertNotIn("_fetch", got["closeOut"])
        api["/v1/perps/fills"] = ondo.ApiError("x", "y", 429)
        got, _ = self.run_main(LIVE, api)
        self.assertEqual((got["status"], got["data"]["positions"][0]["openedAt"]), ("done", None))

    def test_a_missing_mark_falls_back_to_the_mid_and_a_thin_book_is_not_closable(self):
        api = {"/v1/perps/balance": BALANCE, "/v1/perps/positions": [{**POSITION, "markPrice": None}],
               "/v1/perps/orders": [], "/v1/account": {}}
        row = self.run_main(LIVE, api)[0]["closeOut"]["positions"][0]
        self.assertEqual((row["fairPrice"], row["fairSource"]), (100.0, "mid"))
        ondo._book = lambda market: ([(Decimal("99.9"), Decimal("1"))], [(Decimal("100.1"), Decimal("1"))])
        row = self.run_main(LIVE, api)[0]["closeOut"]["positions"][0]
        self.assertEqual(row["closable"], False)
        ondo._book = lambda market: ([], [])
        row = self.run_main(LIVE, api)[0]["closeOut"]["positions"][0]
        self.assertEqual((row["closePrice"], row["fairPrice"], row["closable"]), (None, None, False))

    def test_run_as_a_script_a_close_out_failure_keeps_its_own_code(self):
        driver = "\n".join([
            "import json, os, runpy, sys",
            f"sys.path.insert(0, {str(SCRIPTS)!r})",
            "sys.dont_write_bytecode = True",
            "import ondo",
            f"ondo.TRANSIT_FILE = os.path.join({self.tmp.name!r}, 'in-transit.json')",
            f"ondo.DEPOSIT_TO_FILE = os.path.join({self.tmp.name!r}, 'deposit-to.json')",
            "ondo._vault = lambda cmd, owner, *a, send=None: {'ok': True, 'state': 'ok', 'session': "
            "{'termsAccepted': True, 'apiKey': {'keyId': 'k', 'secret': 's'}}}",
            "def http(method, path, **kw):",
            "    if path.startswith('/v1/wallet'):",
            "        return []",
            "    raise ondo.ApiError('busy', 'slow down', 429)",
            "ondo._http = http",
            f"sys.argv = ['portfolio.py', '--address', {WALLET!r}]",
            f"runpy.run_path({str(SCRIPTS / 'portfolio.py')!r}, run_name='__main__')",
        ])
        done = subprocess.run([sys.executable, "-c", driver], capture_output=True, text=True, timeout=30)
        got = json.loads(done.stdout)
        self.assertEqual(got["error"]["code"], "RATE_LIMITED", done.stderr)

    def test_an_error_carries_known_account_only_when_the_wallet_has_an_account(self):
        down = {"/v1/perps/balance": ondo.ApiError("x", "y", 503)}
        ondo._vault = vault({"termsAccepted": True})
        got, _ = self.run_main(LIVE, down)
        self.assertEqual((got["error"]["code"], got["knownAccount"]), ("VENUE_DOWN", True))
        ondo._vault = vault({})
        self.assertNotIn("knownAccount", self.run_main(LIVE, down)[0])
        ondo._vault = lambda *a, **k: (_ for _ in ()).throw(ondo.Refused("no vault"))
        self.assertNotIn("knownAccount", self.run_main(LIVE, down)[0])
        got, _ = self.run_main(LIVE, down, ["--address", "nope"])
        self.assertNotIn("knownAccount", got)
        ondo._vault = vault({})
        ondo.transit_add(WALLET, "withdrawal", Decimal("5"), "k")
        self.assertTrue(self.run_main(LIVE, down)[0]["knownAccount"])


if __name__ == "__main__":
    unittest.main()
