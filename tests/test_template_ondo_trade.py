"""`templates/ondo-trade/duty.py` against a stand-in `bevo` and a scripted Ondo helper.

Each test runs the program to the end of its ticks, or to `bevo.done()`, and reads what it
sent: helper commands, the acp deposit, notes and status lines.
"""
import json
import pathlib
import sys
import tempfile
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
DUTY = ROOT / "templates" / "ondo-trade" / "duty.py"
SERVICE = "0b6f6a51-8a7e-4c39-9a2c-9d1c1f6f0c11"
ADDRESS = "0x" + "ab" * 20


class Result:
    def __init__(self, exit_code, raw=None, stderr=""):
        self.exit_code, self.raw, self.stderr = exit_code, raw, stderr
        raw = raw if isinstance(raw, dict) else {}
        # As bevo.run reads it: the answer's own `ok` first, else the exit code.
        self.ok = None if exit_code is None else raw["ok"] if "ok" in raw else (exit_code == 0)
        self.status, self.code = raw.get("status"), raw.get("code")
        self.message = stderr or None


class Done(SystemExit):
    pass


class Ondo:
    """A small Ondo account the helper commands read and change."""

    def __init__(self, action="open-account", scope="duty", available=0.0, mark=100.0, positions=None):
        self.action, self.scope, self.available, self.mark = action, scope, available, mark
        self.positions = positions or []
        self.orders = {}
        self.calls = []
        self.credit = 0.0
        self.script = {}

    def answer(self, words):
        cmd = words[0]
        self.calls.append(words)
        planned = self.script.get(cmd)
        if planned:
            got = planned.pop(0)
            if got is not None:
                return got(words) if callable(got) else got
        return getattr(self, "do_" + cmd.replace("-", "_"))(self.args(words))

    @staticmethod
    def args(words):
        out, i = {}, 1
        while i < len(words):
            if i + 1 < len(words) and not words[i + 1].startswith("--"):
                out[words[i]] = words[i + 1]
                i += 2
            else:
                out[words[i]] = True
                i += 1
        return out

    def do_status(self, a):
        return Result(0, {"action": self.action, "walletScope": self.scope})

    def do_login(self, a):
        self.action = "ready"
        return Result(0, {"done": True, "action": "ready", "withdrawalAddress": "added"})

    def do_quote(self, a):
        margin, lev = float(a["--margin"]), int(a["--leverage"])
        size = margin * lev / self.mark
        fee = round(margin * lev * 0.0005, 4)
        out = {"market": "NVDA-USD.P", "side": a["--side"], "size": round(size, 4), "price": self.mark,
               "worst_price": round(self.mark * 1.005, 2), "margin_usd": margin, "fee_usd": fee, "leverage": lev,
               "available_usd": self.available,
               "account": {"positions": [{"market": p["market"]} for p in self.positions]}}
        reasons = []
        if margin + fee > self.available:
            reasons.append(f"it needs ${margin + fee} of margin and fee; only ${self.available} is available")
        out.update(tradeable=not reasons, reasons=reasons)
        return Result(0, out)

    def do_deposit_plan(self, a):
        return Result(0, {"depositAddress": ADDRESS, "chainId": 1, "amountUsd": float(a["--amount"])})

    def do_open(self, a):
        size = float(a["--size"])
        row = {"orderId": "o1", "key": a["--key"], "market": "NVDA-USD.P", "status": "filled",
               "filledSize": size, "avgFillPrice": self.mark, "feeUsd": 0.01}
        self.orders[a["--key"]] = row
        lev = int(a["--leverage"])
        self.positions.append({"market": "NVDA-USD.P", "side": "long", "size": size, "entryPrice": self.mark,
                               "leverage": lev})
        return Result(0, {"done": True, "action": "open", **row,
                          "position": {"liquidationPrice": 80.5 if lev > 1 else None}})

    def do_close(self, a):
        pos = self.positions[0]
        size = float(a.get("--size") or pos["size"])
        pnl = (self.mark - pos["entryPrice"]) * size
        row = {"orderId": "c1", "key": a["--key"], "market": "NVDA-USD.P", "status": "filled", "filledSize": size,
               "avgFillPrice": self.mark, "feeUsd": 0.01, "realizedPnlUsd": round(pnl, 4)}
        self.orders[a["--key"]] = row
        pos["size"] -= size
        if pos["size"] <= 1e-12:
            self.positions.remove(pos)
        return Result(0, {"done": True, "action": "close", **row, "stillOpen": max(pos["size"], 0)})

    def do_order(self, a):
        row = self.orders.get(a["--key"])
        return Result(0, {"found": True, **row} if row else {"found": False})

    def do_account(self, a):
        rows = []
        for p in self.positions:
            pnl = (self.mark - p["entryPrice"]) * p["size"]
            rows.append({"market": p["market"], "side": p["side"], "size": p["size"], "entryPrice": p["entryPrice"],
                         "markPrice": self.mark, "leverage": p["leverage"], "unrealizedPnlUsd": round(pnl, 4),
                         "liquidationPrice": None})
        return Result(0, {"exists": True, "availableUsd": self.available, "positions": rows})


class FakeBevo(types.ModuleType):
    def __init__(self, ondo, ticks, state, acp=None, settled="executed", marks=None):
        super().__init__("bevo")
        self.SERVICE_ID = SERVICE
        self.ondo, self.n_ticks, self.state = ondo, ticks, state
        self.acp_answers = list(acp or [])
        self.settled_fate = settled
        self.marks = list(marks or [])
        self.acp_calls, self.notes, self.statuses, self.fails, self.logs = [], [], [], [], []
        self.dones = []

    def run(self, argv, timeout=300):
        if argv[0] == "acp":
            self.acp_calls.append(argv)
            got = self.acp_answers.pop(0) if self.acp_answers else {"executed": True}
            if got.get("executed"):
                self.ondo.available += self.ondo.credit
            return Result(0, got)
        assert argv[0] == "python3" and argv[1].endswith("/ondo.py"), argv
        return self.ondo.answer(list(argv[2:]))

    def ticks(self):
        for _ in range(self.n_ticks):
            if self.marks:
                self.ondo.mark = self.marks.pop(0)
            yield object()

    def settled(self, key, route=None, wait=0, again=False):
        return self.settled_fate

    def failure(self, key, route=None):
        return "declined"

    def status(self, name, **values):
        self.statuses.append((name, values))

    def notify(self, name, quiet=False, push=None, **values):
        self.notes.append((name, values))

    def fail(self, reason):
        self.fails.append(reason)

    def log(self, line):
        self.logs.append(line)

    def done(self, name=None, **values):
        self.dones.append((name, values))
        raise Done(0)


PARAMS = {"MARKET": "NVDA", "SIDE": "long", "MARGIN_USD": 5, "LEVERAGE": 1, "TAKE_PROFIT_PCT": 5, "PCT_OF": "margin"}


def run(ondo, ticks=3, params=None, helper=True, state=None, **kw):
    with tempfile.TemporaryDirectory() as scripts:
        if helper:
            (pathlib.Path(scripts) / "ondo.py").write_text("")
        settings = {"ONDO_SCRIPTS": scripts, **PARAMS, **(params or {})}
        fake = FakeBevo(ondo, ticks, state if state is not None else {}, **kw)
        old_bevo = sys.modules.get("bevo")
        sys.modules["bevo"] = fake
        env = {"PARAMS": json.dumps(settings)}
        import os
        saved = os.environ.get("PARAMS")
        os.environ.update(env)
        try:
            exec(compile(DUTY.read_text(), str(DUTY), "exec"), {"__name__": "__main__"})
        except Done:
            pass
        finally:
            if saved is None:
                os.environ.pop("PARAMS", None)
            else:
                os.environ["PARAMS"] = saved
            if old_bevo is None:
                sys.modules.pop("bevo", None)
            else:
                sys.modules["bevo"] = old_bevo
        return fake


def commands(ondo, name):
    return [c for c in ondo.calls if c[0] == name]


class OndoTradeTest(unittest.TestCase):
    def test_fresh_wallet_signs_in_deposits_once_opens_and_closes_at_target(self):
        ondo = Ondo()
        ondo.credit = 5.12
        fake = run(ondo, ticks=4, marks=[100.0, 103.0, 105.2, 105.2])
        self.assertEqual(commands(ondo, "login"), [["login", "--accept-terms"]])
        self.assertEqual(len(fake.acp_calls), 1)
        deposit = fake.acp_calls[0]
        self.assertIn("--recipient", deposit)
        self.assertEqual(deposit[deposit.index("--recipient") + 1], ADDRESS)
        self.assertEqual(deposit[deposit.index("--amount-in") + 1], "5.15")
        self.assertEqual(deposit[deposit.index("--chain-out") + 1], "1")
        self.assertEqual(deposit[deposit.index("--idempotency-key") + 1], f"ot:{SERVICE}:deposit:0")
        self.assertEqual(len(commands(ondo, "open")), 1)
        self.assertEqual(len(commands(ondo, "close")), 1)
        self.assertNotIn("--size", commands(ondo, "close")[0])
        name, values = fake.dones[-1]
        self.assertEqual(name, "closed")
        self.assertAlmostEqual(values["pnl"], 0.26, places=2)
        self.assertIn("opened", [n for n, _ in fake.notes])
        self.assertIn(("holding", {"pct": 3.0}), fake.statuses)
        self.assertEqual(fake.fails, [])

    def test_every_key_fits_ondos_client_order_id(self):
        ondo = Ondo(action="ready", available=50)
        run(ondo, ticks=2, marks=[100.0, 106.0])
        keys = [c[c.index("--key") + 1] for c in ondo.calls if "--key" in c]
        self.assertTrue(keys)
        self.assertTrue(all(len(k) <= 64 for k in keys), keys)

    def test_no_deposit_when_the_account_already_covers_the_margin(self):
        ondo = Ondo(action="ready", available=50)
        fake = run(ondo, ticks=1)
        self.assertEqual(fake.acp_calls, [])
        self.assertEqual(len(commands(ondo, "open")), 1)

    def test_missing_helper_ends_with_the_path_rather_than_failing_every_tick(self):
        fake = run(Ondo(), helper=False)
        name, values = fake.dones[-1]
        self.assertEqual(name, "bad_settings")
        self.assertIn("ondo.py", values["why"])
        self.assertEqual(fake.fails, [])

    def test_an_unclear_open_that_landed_is_taken_from_order_by_key_not_sent_again(self):
        ondo = Ondo(action="ready", available=50)

        def lost(words):
            ondo.do_open(Ondo.args(words))
            return Result(None, None, "timed out")

        ondo.script["open"] = [lost]
        fake = run(ondo, ticks=2, marks=[100.0, 100.0])
        self.assertEqual(len(commands(ondo, "open")), 1)
        self.assertEqual(commands(ondo, "order")[0][2], f"ot:{SERVICE}:open:0")
        self.assertIn("opened", [n for n, _ in fake.notes])

    def test_an_open_ondo_never_placed_is_retried_under_a_new_key_then_given_up(self):
        ondo = Ondo(action="ready", available=50)
        refused = Result(1, None, "error: the market moved past the agreed price; nothing was sent\n")
        ondo.script["open"] = [refused] * 10
        fake = run(ondo, ticks=10)
        keys = [c[c.index("--key") + 1] for c in commands(ondo, "open")]
        self.assertEqual(keys, [f"ot:{SERVICE}:open:{n}" for n in range(5)])
        name, values = fake.dones[-1]
        self.assertEqual(name, "open_failed")
        self.assertIn("market moved", values["why"])

    def test_nothing_filled_quotes_again_next_tick(self):
        ondo = Ondo(action="ready", available=50)
        ondo.script["open"] = [Result(0, {"done": True, "status": "canceled", "filledSize": 0})]
        fake = run(ondo, ticks=1)
        keys = [c[c.index("--key") + 1] for c in commands(ondo, "open")]
        self.assertEqual(keys, [f"ot:{SERVICE}:open:0", f"ot:{SERVICE}:open:1"])
        self.assertIn("opened", [n for n, _ in fake.notes])

    def test_stop_loss_on_price_closes(self):
        ondo = Ondo(action="ready", available=50)
        fake = run(ondo, ticks=2, params={"LEVERAGE": 5, "STOP_LOSS_PCT": 2, "PCT_OF": "price"},
                   marks=[99.0, 97.9])
        self.assertEqual(len(commands(ondo, "close")), 1)
        self.assertEqual(fake.dones[-1][0], "closed")
        self.assertLess(fake.dones[-1][1]["pnl"], 0)

    def test_margin_basis_counts_leverage(self):
        ondo = Ondo(action="ready", available=50)
        fake = run(ondo, ticks=1, params={"LEVERAGE": 5}, marks=[101.0])
        self.assertEqual(len(commands(ondo, "close")), 1)
        self.assertEqual(fake.dones[-1][0], "closed")

    def test_a_close_that_leaves_some_open_closes_the_rest_even_below_target(self):
        ondo = Ondo(action="ready", available=50)
        part = {"n": 0}

        def half(words):
            a = Ondo.args(words)
            pos = ondo.positions[0]
            words2 = words + ["--size", str(pos["size"] / 2)] if part["n"] == 0 else words
            part["n"] += 1
            return ondo.do_close(Ondo.args(words2) | {"--key": a["--key"]})

        ondo.script["close"] = [half, None]
        fake = run(ondo, ticks=3, marks=[105.5, 101.0, 101.0])
        self.assertEqual(len(commands(ondo, "close")), 2)
        self.assertEqual(fake.dones[-1][0], "closed")

    def test_a_position_closed_outside_the_duty_ends_it(self):
        ondo = Ondo(action="ready", available=50)
        fake = run(ondo, ticks=2, marks=[100.0, 100.0],
                   state={"ready": True, "opened": {"market": "NVDA-USD.P", "size": 0.05, "price": 100,
                                                    "leverage": 1}})
        self.assertEqual(fake.dones[-1][0], "gone")

    def test_main_wallet_never_adds_to_a_position_it_did_not_open(self):
        ondo = Ondo(action="ready", scope="main", available=50,
                    positions=[{"market": "NVDA-USD.P", "side": "long", "size": 1, "entryPrice": 90, "leverage": 1}])
        fake = run(ondo, ticks=1)
        self.assertEqual(fake.dones[-1][0], "already_holding")
        self.assertEqual(commands(ondo, "open"), [])
        self.assertEqual([n for n, _ in fake.notes], ["main_wallet"])

    def test_main_wallet_closes_only_its_own_size(self):
        ondo = Ondo(action="ready", scope="main", available=50)
        fake = run(ondo, ticks=1, marks=[106.0])
        close = commands(ondo, "close")[0]
        self.assertEqual(close[close.index("--size") + 1], "0.05")
        self.assertEqual(fake.dones[-1][0], "closed_main")

    def test_a_card_left_with_the_owner_ends_the_duty(self):
        ondo = Ondo(action="ready", available=50)
        ondo.script["open"] = [Result(0, {"done": False, "needsApproval": True, "filed": True})]
        fake = run(ondo, ticks=1)
        self.assertEqual(fake.dones[-1][0], "needs_auto")

    def test_a_deposit_the_wallet_cannot_cover_yet_waits_and_sends_again_later(self):
        ondo = Ondo(action="ready", available=0)
        ondo.credit = 5.12
        fake = run(ondo, ticks=2, acp=[{"ok": False, "code": "wallet_short"}, {"executed": True}])
        keys = [c[c.index("--idempotency-key") + 1] for c in fake.acp_calls]
        self.assertEqual(keys, [f"ot:{SERVICE}:deposit:0", f"ot:{SERVICE}:deposit:1"])
        self.assertIn(("waiting_funds", {}), fake.statuses)

    def test_the_main_wallet_sign_in_card_waits_without_failing(self):
        ondo = Ondo(action="login", scope="main")
        ondo.script["login"] = [Result(0, {"done": False, "needsApproval": True})] * 3
        fake = run(ondo, ticks=2)
        self.assertEqual(fake.fails, [])
        self.assertEqual(fake.statuses[-1], ("sign_in_card", {}))
        self.assertEqual(commands(ondo, "quote"), [])


if __name__ == "__main__":
    unittest.main()
