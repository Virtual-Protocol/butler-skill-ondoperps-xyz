"""`templates/ondo-delta-neutral/duty.py` against a stand-in `bevo`, a scripted Ondo helper and a
small Hyperliquid account.

Each test runs the program to the end of its ticks, or to `bevo.done()`, and reads what it sent and
what the two venues hold afterwards. The stand-in venues keep a signed position, an entry price and
cash, so a move in the mark shows up in each account's worth the way it does at the venue.
"""
import json
import math
import os
import pathlib
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
DUTY = ROOT / "templates" / "ondo-delta-neutral" / "duty.py"
RECIPE = json.loads((ROOT / "templates" / "ondo-delta-neutral" / "recipe.json").read_text())
SERVICE = "0b6f6a51-8a7e-4c39-9a2c-9d1c1f6f0c11"
STEP = 0.0001


class Result:
    def __init__(self, exit_code, raw=None, stderr=""):
        self.exit_code, self.raw, self.stderr = exit_code, raw, stderr


class Done(SystemExit):
    pass


def args_of(words):
    out, i = {}, 1
    while i < len(words):
        if i + 1 < len(words) and not words[i + 1].startswith("--"):
            out[words[i]] = words[i + 1]
            i += 2
        else:
            out[words[i]] = True
            i += 1
    return out


def aligned(size):
    return abs(size / STEP - round(size / STEP)) < 1e-6


class Leg:
    """One venue's account: cash, a signed position (+ is long) and its entry price."""

    def __init__(self):
        self.cash, self.size, self.entry = 0.0, 0.0, None

    def worth(self, mark):
        return self.cash + (self.size * (mark - self.entry) if self.size else 0)

    def fill(self, delta, price):
        if self.size == 0 or (self.size > 0) == (delta > 0):
            total = self.size + delta
            self.entry = (abs(self.size) * (self.entry or 0) + abs(delta) * price) / abs(total)
            self.size = round(total, 8)
            return
        closed = math.copysign(min(abs(delta), abs(self.size)), self.size)
        self.cash += closed * (price - self.entry)
        self.size = round(self.size + delta, 8)
        if self.size == 0:
            self.entry = None
        elif (self.size > 0) != (closed > 0):
            self.entry = price


class World:
    """Ondo behind the helper's commands, and Hyperliquid behind `acp trade` and `bevo.orders`."""

    def __init__(self, mark=60000.0, ready_steps=(), scope="duty"):
        self.mark, self.clock, self.scope = mark, 1_800_000_000.0, scope
        self.ondo, self.hl = Leg(), Leg()
        self.ready_steps = list(ready_steps)  # what `ready` answers, in turn, before Ondo's credit
        self.credited = False
        self.resting, self.calls, self.script = [], [], {}
        self.hl_mode = "fill"                 # fill, refuse, or stuck (placed and never settled)
        self.hl_main_account = False
        self.sizes = []                       # the Ondo side after each fill

    # ---- the Ondo helper ----

    def answer(self, words):
        self.calls.append(words)
        planned = self.script.get(words[0])
        if planned:
            got = planned.pop(0)
            got = got(words) if callable(got) else got
            if got is not None:
                return got
        return getattr(self, "do_" + words[0])(args_of(words))

    def ondo_fill(self, delta, price):
        self.ondo.fill(delta, price)
        self.sizes.append(abs(self.ondo.size))

    def fill_resting(self):
        for order in self.resting:
            delta = order["size"] if order["side"] == "buy" else -order["size"]
            self.ondo_fill(delta, order["price"])
        self.resting = []

    def do_ready(self, a):
        out = {"ok": True, "walletScope": self.scope}
        if self.ready_steps:
            return Result(0, {"status": self.ready_steps.pop(0), **out})
        if not self.credited:
            self.credited = True
            self.ondo.cash += float(a["--deposit"]) * 0.995
        return Result(0, {"status": "ready", **out})

    def do_account(self, a):
        positions = []
        if self.ondo.size:
            # Ondo's netQuantity is negative for a short.
            positions.append({"market": "BTC-USD.P", "side": "long" if self.ondo.size > 0 else "short",
                              "size": self.ondo.size, "markPrice": self.mark})
        return Result(0, {"ok": True, "exists": True, "equityUsd": round(self.ondo.worth(self.mark), 2),
                          "positions": positions, "openOrders": [dict(o) for o in self.resting]})

    def do_market(self, a):
        return Result(0, {"ok": True, "bid": self.mark - 1, "ask": self.mark + 1, "sizeStep": STEP})

    def do_open(self, a):
        sign = 1 if a["--side"] == "long" else -1
        if "--margin" in a:
            size = math.floor(float(a["--margin"]) * int(a["--leverage"]) / self.mark / STEP) * STEP
            self.ondo_fill(sign * size, self.mark)
            return Result(0, {"ok": True, "done": True, "status": "filled", "filledSize": size})
        assert "--post-only" in a and aligned(float(a["--size"])), a
        return self.rest("buy" if sign > 0 else "sell", a, reduce_only=False)

    def do_close(self, a):
        held = self.ondo.size
        if "--limit" in a:
            assert aligned(float(a["--size"])) and float(a["--size"]) <= abs(held) + 1e-9, a
            return self.rest("sell" if held > 0 else "buy", a, reduce_only=True)
        part = float(a["--size"]) if "--size" in a else abs(held) * float(a.get("--percent", 100)) / 100
        part = round(math.floor(part / STEP + 1e-6) * STEP, 8)
        self.ondo_fill(-math.copysign(part, held), self.mark)
        return Result(0, {"ok": True, "done": True, "status": "filled", "filledSize": part})

    def rest(self, side, a, reduce_only):
        self.resting.append({"orderId": "r%d" % len(self.calls), "key": a["--key"], "market": "BTC-USD.P", "side": side,
                             "price": float(a["--limit"]), "size": float(a["--size"]), "status": "open",
                             "reduceOnly": reduce_only})
        return Result(0, {"ok": True, "done": True, "status": "open"})

    def do_cancel(self, a):
        assert "--all" in a, a
        self.resting = []
        return Result(0, {"ok": True, "done": True})

    # ---- Hyperliquid ----

    def hl_status(self):
        out = {"accountValue": "%.6f" % self.hl.worth(self.mark),
               "positions": [{"token": "BTC", "size": str(self.hl.size)}] if self.hl.size else []}
        if not self.hl_main_account:
            out["wallet"] = {"walletId": "w1", "address": "0xduty"}
        return Result(0, out)

    def hl_execute(self, argv):
        a = args_of(argv[1:])
        if "--token-in" in a:
            assert (a["--chain-in"], a["--chain-out"]) == ("8453", "1337"), a
            self.hl.cash += float(a["--amount-in"]) * 0.995
            return
        assert a["--token"] == "BTC", a
        sign = 1 if a["--side"] == "long" else -1
        if "--reduce-only" in a:
            size = float(a["--size"])
            assert self.hl.size and (self.hl.size > 0) != (sign > 0) and size <= abs(self.hl.size) + 1e-9, a
        else:
            assert float(a["--amount-usdc"]) >= 15 and a["--leverage"].isdigit(), a
            size = round(float(a["--amount-usdc"]) / self.mark, 5)
        self.hl.fill(sign * size, self.mark)


class Orders:
    def __init__(self, world):
        self.world, self.placed, self.out, self.finished, self.approval = world, [], [], [], 0

    def place(self, ref, argv):
        assert "--idempotency-key" not in argv and all(isinstance(word, str) for word in argv), argv
        if ref in [r for r, _ in self.placed]:
            return "known"
        self.placed.append((ref, argv))
        if self.world.hl_mode == "stuck":
            self.out.append(ref)
        elif self.world.hl_mode == "refuse":
            self.finished.append(types.SimpleNamespace(ref=ref, fate="refused", reason="not enough margin"))
        else:
            self.world.hl_execute(argv)
            self.finished.append(types.SimpleNamespace(ref=ref, fate="bought", reason=None))
        return "placed"

    def settle(self, wait=60):
        done, self.finished = self.finished, []
        return done

    @property
    def open(self):
        return types.SimpleNamespace(placed=len(self.out), approval=self.approval, queued=0)


class FakeBevo(types.ModuleType):
    def __init__(self, world, ticks, state, each_tick, service):
        super().__init__("bevo")
        self.SERVICE_ID = service
        self.world, self.n_ticks, self.state, self.each_tick = world, ticks, state, each_tick
        self.orders = Orders(world)
        world.bevo = self  # so a test's each_tick can reach what the program has sent so far
        self.notes, self.statuses, self.fails, self.logs, self.dones = [], [], [], [], []

    def run(self, argv, timeout=300):
        if argv[:3] == ["acp", "trade", "hl-status"]:
            return self.world.hl_status()
        assert argv[0] == "python3" and argv[1].endswith("/ondo.py"), argv
        return self.world.answer(list(argv[2:]))

    def ticks(self):
        for i in range(self.n_ticks):
            self.world.clock += 60
            if self.each_tick:
                self.each_tick(i, self.world)
            yield object()

    def status(self, name, **values):
        assert name in RECIPE["status"], name
        self.statuses.append((name, values))

    def notify(self, name, quiet=False, push=None, **values):
        assert name in RECIPE["notes"], name
        self.notes.append((name, values))

    def done(self, name=None, **values):
        assert name in RECIPE["notes"], name
        self.dones.append((name, values))
        raise Done(0)

    def fail(self, reason):
        self.fails.append(reason)

    def log(self, line):
        self.logs.append(line)

    def sleep(self, seconds):
        assert 1 <= seconds <= 20, seconds


PARAMS = {"MARKET": "BTC", "MARGIN_USD": 100}
OPEN_STATE = {"phase": "run"}  # funded and past setup, nothing opened yet


def funded(world, each=104.0):
    world.ondo.cash = world.hl.cash = each
    world.credited = True
    return world


def run(world, ticks=3, params=None, state=None, each_tick=None, helper=True, service=SERVICE):
    with tempfile.TemporaryDirectory() as scripts:
        if helper:
            (pathlib.Path(scripts) / "ondo.py").write_text("")
        fake = FakeBevo(world, ticks, dict(state or {}), each_tick, service)
        settings = {"ONDO_SCRIPTS": scripts, **PARAMS, **(params or {})}
        old_bevo, saved = sys.modules.get("bevo"), os.environ.get("PARAMS")
        sys.modules["bevo"] = fake
        os.environ["PARAMS"] = json.dumps(settings)
        try:
            with mock.patch("time.time", lambda: world.clock):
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


def commands(world, name):
    return [c for c in world.calls if c[0] == name]


def hedges(fake):
    return [argv for ref, argv in fake.orders.placed if ref != "fund"]


def opt(words, name):
    return words[words.index(name) + 1] if name in words else None


def refusal(why):
    return Result(1, None, "error: %s\n" % why)


class SetupTest(unittest.TestCase):
    def test_ondo_is_funded_first_then_hyperliquid_and_both_sides_open_the_same_size(self):
        world = World(ready_steps=["waiting_funds", "bridging", "crediting"])
        seen = []
        fake = run(world, ticks=4, each_tick=lambda i, w: seen.append(len(w.bevo.orders.placed)))

        ready = commands(world, "ready")[0]
        self.assertEqual((opt(ready, "--deposit"), opt(ready, "--key")), ("105", "dn:%s:setup" % SERVICE))
        self.assertIn("--accept-terms", ready)
        # Nothing goes to Hyperliquid while Ondo's deposit has not left the wallet.
        self.assertEqual(seen[0], 0)
        fund = [argv for ref, argv in fake.orders.placed if ref == "fund"]
        self.assertEqual(len(fund), 1)
        self.assertEqual(opt(fund[0], "--amount-in"), "105")

        opened = commands(world, "open")
        self.assertEqual(len(opened), 1)
        self.assertEqual((opt(opened[0], "--side"), opt(opened[0], "--margin"), opt(opened[0], "--leverage")),
                         ("short", "100", "2"))
        self.assertEqual(len(hedges(fake)), 1)
        self.assertEqual((opt(hedges(fake)[0], "--side"), opt(hedges(fake)[0], "--leverage")), ("long", "2"))
        self.assertAlmostEqual(world.ondo.size, -0.0033)
        self.assertAlmostEqual(world.hl.size, 0.0033)
        self.assertEqual([name for name, _ in fake.notes], ["opened"])
        self.assertEqual(fake.statuses[-1], ("holding", {"size": 0.0033}))
        self.assertEqual(fake.fails, [])

    def test_the_main_wallet_and_a_wallet_that_asks_for_cards_end_at_once(self):
        fake = run(World(scope="main"))
        self.assertEqual(fake.dones, [("main_wallet", {})])

        for answer in ({"status": "signing_in", "needsApproval": True}, {"status": "deposit_card"}):
            world = World()
            world.script["ready"] = [Result(0, {"ok": True, **answer})]
            fake = run(world)
            self.assertEqual(fake.dones, [("needs_auto", {})])
            self.assertEqual(fake.orders.placed, [])

    def test_money_that_never_reaches_a_venue_ends_with_nothing_open(self):
        world = World(ready_steps=["bridging", "short"])
        fake = run(world)
        self.assertEqual(fake.dones[0][0], "ondo_unfunded")

        world = World(ready_steps=["bridging"] * 9)
        world.hl_mode = "refuse"
        fake = run(world)
        self.assertEqual(fake.dones, [("hl_unfunded", {"why": "not enough margin"})])

        # Three hours on, whichever venue still lacks its margin ends it.
        world = World(ready_steps=["bridging"] * 400)
        fake = run(world, ticks=185)
        self.assertEqual(fake.dones[0][0], "ondo_unfunded")

        world = World()
        world.hl_mode = "stuck"
        fake = run(world, ticks=185)
        self.assertEqual(fake.dones[0][0], "hl_unfunded")
        self.assertEqual(commands(world, "open"), [])

    def test_a_card_on_the_hyperliquid_deposit_ends_it_before_anything_opens(self):
        world = World(ready_steps=["bridging"] * 9)
        fake = run(world, ticks=2, each_tick=lambda i, w: setattr(w.bevo.orders, "approval", 1))
        self.assertEqual(fake.dones, [("needs_auto", {})])
        self.assertEqual(commands(world, "open"), [])

    def test_bad_settings_end_before_anything_is_sent(self):
        for params, word in (({"MARKET": "NVDA"}, "MARKET"), ({"MARGIN_USD": 10}, "MARGIN_USD"),
                             ({"LEVERAGE": 8}, "LEVERAGE"), ({"ONDO_SIDE": "flat"}, "ONDO_SIDE"),
                             ({"QUOTE_USD": 30}, "WEEKLY_VOLUME_USD"),
                             ({"WEEKLY_VOLUME_USD": 5000, "QUOTE_USD": 60}, "fifth")):
            world = World()
            fake = run(world, params=params)
            self.assertEqual(fake.dones[0][0], "bad_settings", params)
            self.assertIn(word, fake.dones[0][1]["why"])
            self.assertEqual(world.calls, [])
        fake = run(World(), helper=False)
        self.assertIn("helper", fake.dones[0][1]["why"])


class OpenTest(unittest.TestCase):
    def test_an_open_whose_answer_was_lost_is_found_in_the_account_and_not_sent_again(self):
        world = funded(World())

        def lost(words):
            world.do_open(args_of(words))
            return Result(None, None, "")

        world.script["open"] = [lost]
        fake = run(world, state=OPEN_STATE)
        self.assertEqual(len(commands(world, "open")), 1)
        self.assertAlmostEqual(world.ondo.size, -world.hl.size)
        self.assertEqual([name for name, _ in fake.notes], ["opened"])

    def test_a_restart_with_ondo_already_open_hedges_it_and_opens_nothing(self):
        world = funded(World())
        world.ondo.fill(-0.0033, 60000)
        fake = run(world, ticks=1, state=OPEN_STATE)
        self.assertEqual(commands(world, "open"), [])
        self.assertAlmostEqual(world.hl.size, 0.0033)
        self.assertEqual(fake.state["size"], 0.0033)

    def test_an_ondo_open_that_never_fills_ends_with_nothing_on_either_venue(self):
        world = funded(World())
        world.script["open"] = [refusal("not opened: BTC is not open. Nothing was sent")] * 5
        fake = run(world, ticks=8, state=OPEN_STATE)
        self.assertEqual(len(commands(world, "open")), 5)
        self.assertEqual(fake.dones, [("open_failed", {"why": "not opened: BTC is not open. Nothing was sent"})])
        self.assertEqual(hedges(fake), [])

    def test_hyperliquid_refusing_the_hedge_closes_the_ondo_side_again(self):
        world = funded(World())
        world.hl_mode = "refuse"
        fake = run(world, ticks=10, state=OPEN_STATE)
        self.assertEqual(len(hedges(fake)), 3)
        self.assertEqual((world.ondo.size, world.hl.size), (0, 0))
        self.assertEqual(fake.dones[0][0], "closed_unhedged")
        self.assertEqual(fake.dones[0][1]["why"], "not enough margin")
        self.assertEqual(fake.notes, [])  # never told the hedge was open: Hyperliquid never held its side

    def test_long_on_ondo_puts_the_short_on_hyperliquid(self):
        world = funded(World())
        run(world, ticks=1, params={"ONDO_SIDE": "long"}, state=OPEN_STATE)
        self.assertAlmostEqual(world.ondo.size, 0.0033)
        self.assertAlmostEqual(world.hl.size, -0.0033)


class KeeperTest(unittest.TestCase):
    def opened(self, **params):
        world = funded(World())
        fake = run(world, ticks=0, params=params, state=OPEN_STATE)
        return world, dict(fake.state)

    def test_hyperliquid_follows_ondo_and_leaves_a_gap_under_fifteen_dollars(self):
        world, state = self.opened()
        world.ondo.fill(0.0010, 60000)  # $60 of the Ondo short is gone
        fake = run(world, ticks=0, state=state)
        self.assertEqual(len(hedges(fake)), 1)
        self.assertEqual((opt(hedges(fake)[0], "--side"), opt(hedges(fake)[0], "--size")), ("short", "0.001"))
        self.assertIn("--reduce-only", hedges(fake)[0])
        self.assertAlmostEqual(world.hl.size, 0.0023)

        world.ondo.fill(0.0002, 60000)  # $12: not worth an order
        fake = run(world, ticks=1, state=state)
        self.assertEqual(hedges(fake), [])

    def test_the_loss_limit_closes_both_sides_and_finishes_with_the_result(self):
        world, state = self.opened()
        world.ondo.cash -= 7  # fees and funding: 3% of the $208 it started with is $6.24
        fake = run(world, ticks=2, state=state)
        self.assertEqual((world.ondo.size, world.hl.size), (0, 0))
        self.assertEqual(len(commands(world, "close")), 1)
        self.assertIn("--reduce-only", hedges(fake)[0])
        self.assertEqual(fake.dones, [("closed_loss", {"value": 201.0, "result": -7.0, "limit": 3})])
        self.assertEqual(fake.state["phase"], "done")

    def test_a_finished_duty_that_is_resumed_does_nothing(self):
        world = funded(World())
        fake = run(world, ticks=2, state={"phase": "done"})
        self.assertEqual((world.calls, fake.orders.placed, fake.dones), ([], [], []))

    def test_run_days_closes_both_sides(self):
        world, state = self.opened(RUN_DAYS=1)
        world.clock += 86400
        fake = run(world, ticks=2, params={"RUN_DAYS": 1}, state=state)
        self.assertEqual((world.ondo.size, world.hl.size), (0, 0))
        self.assertEqual(fake.dones[0][0], "closed_time")

    def test_an_ondo_side_that_is_gone_takes_the_hyperliquid_side_with_it(self):
        world, state = self.opened()
        world.ondo.fill(0.0033, 60000)  # liquidated, or closed by hand
        fake = run(world, ticks=2, state=state)
        self.assertEqual(commands(world, "close"), [])
        self.assertEqual(world.hl.size, 0)
        self.assertEqual(fake.dones[0][0], "closed_gone")

    def test_a_move_that_takes_half_of_one_sides_margin_closes_both(self):
        world, state = self.opened()
        world.mark = 74000.0  # +23% at 2x: not yet
        fake = run(world, ticks=1, state=state)
        self.assertEqual((commands(world, "close"), fake.dones), ([], []))
        world.mark = 75100.0  # past +25%: the short has lost half its margin
        fake = run(world, ticks=2, state=dict(fake.state))
        self.assertEqual((world.ondo.size, world.hl.size), (0, 0))
        self.assertEqual(fake.dones[0][0], "closed_moved")
        self.assertAlmostEqual(fake.dones[0][1]["result"], 0, delta=0.5)  # the two sides cancelled out

    def test_once_a_side_is_open_a_failed_step_is_tried_again_and_never_ends_the_duty(self):
        world, state = self.opened()
        world.ondo.cash -= 7
        # The wallet did not sign the close, then Ondo filled nothing, eleven ticks running.
        world.script["close"] = [Result(0, {"ok": True, "needsApproval": True, "filed": True})] + [
            refusal("nobody is quoting BTC-USD.P on that side right now; the position is still open")] * 10
        fake = run(world, ticks=10, state=state)
        self.assertEqual(fake.dones, [])
        self.assertAlmostEqual(world.ondo.size, -world.hl.size)  # still hedged while it waits
        self.assertEqual(len(fake.fails), 1)
        self.assertIn("still closing", fake.fails[0])
        fake = run(world, ticks=2, state=dict(fake.state))
        self.assertEqual((world.ondo.size, world.hl.size), (0, 0))
        self.assertEqual(fake.dones[0][0], "closed_loss")

    def test_an_account_that_cannot_be_read_sends_nothing_and_fails_only_when_it_keeps_on(self):
        world, state = self.opened()
        world.ondo.cash -= 50  # would close at the loss limit, if it could be read
        world.script["account"] = [Result(None, None, "")] * 12
        fake = run(world, ticks=11, state=state)
        self.assertEqual((commands(world, "close"), hedges(fake)), ([], []))
        self.assertEqual(len(fake.fails), 1)  # told once in ten, so the duty is never paused for it
        self.assertEqual(fake.statuses[-1][0], "unclear")

    def test_a_hyperliquid_answer_about_the_main_account_is_not_acted_on(self):
        world, state = self.opened()
        world.hl_main_account = True
        world.ondo.cash -= 50
        fake = run(world, ticks=2, state=state)
        self.assertEqual((commands(world, "close"), hedges(fake)), ([], []))
        self.assertEqual(fake.statuses[-1][0], "unclear")

    def test_nothing_more_goes_to_hyperliquid_while_an_order_is_still_out(self):
        world = funded(World())
        world.hl_mode = "stuck"
        fake = run(world, ticks=4, state=OPEN_STATE)
        self.assertEqual(len(hedges(fake)), 1)
        self.assertEqual(len(commands(world, "open")), 1)


class SmartVolumeTest(unittest.TestCase):
    PARAMS = {"MARGIN_USD": 3000, "WEEKLY_VOLUME_USD": 100000, "QUOTE_USD": 300}

    def test_it_rests_one_reduce_only_order_at_the_bid_and_hedges_the_fill_on_the_next_tick(self):
        world = funded(World(), each=3120.0)
        fake = run(world, ticks=1, params=self.PARAMS, state=OPEN_STATE)
        self.assertEqual(len(world.resting), 1)
        order = world.resting[0]
        # Short on Ondo at its full size: the first order buys some back, resting on the bid.
        self.assertEqual((order["side"], order["price"], order["reduceOnly"]), ("buy", 59999.0, True))
        self.assertTrue(0.6 * 300 / 60000 - STEP <= order["size"] <= 300 / 60000)
        self.assertEqual(len(hedges(fake)), 1)  # the opening hedge only

        world.fill_resting()
        fake2 = run(world, ticks=0, params=self.PARAMS, state=dict(fake.state))
        self.assertEqual(len(hedges(fake2)), 1)
        self.assertIn("--reduce-only", hedges(fake2)[0])
        self.assertAlmostEqual(world.ondo.size, -world.hl.size)
        self.assertAlmostEqual(fake2.state["volume"], order["size"] * 60000, places=2)
        self.assertEqual(fake2.statuses[-1][0], "quoting")

    def test_the_ondo_side_stays_between_80_and_100_percent_and_never_rests_two_orders(self):
        world = funded(World(), each=3120.0)
        most = []

        def each(i, w):
            most.append(len(w.resting))
            w.fill_resting()

        fake = run(world, ticks=120, params=self.PARAMS, state=OPEN_STATE, each_tick=each)
        size = fake.state["size"]
        after_open = world.sizes[1:]
        self.assertGreaterEqual(min(after_open), 0.8 * size - 1e-9)
        self.assertLessEqual(max(after_open), size + 1e-9)
        self.assertLess(min(after_open), 0.85 * size)     # it did walk down
        self.assertGreater(max(after_open), 0.97 * size)  # and came back up
        self.assertLessEqual(max(most), 1)
        self.assertEqual(len(set(round(s, 4) for s in after_open)) > 10, True)  # varied sizes
        # Hedged again within a tick of every fill.
        self.assertLess(abs(world.ondo.size + world.hl.size) * 60000, 300)
        self.assertEqual(fake.fails, [])

    def test_it_stops_at_the_weekly_volume_and_starts_again_the_next_week(self):
        world = funded(World(), each=3120.0)
        params = {**self.PARAMS, "WEEKLY_VOLUME_USD": 500}
        fake = run(world, ticks=30, params=params, state=OPEN_STATE, each_tick=lambda i, w: w.fill_resting())
        self.assertGreaterEqual(fake.state["volume"], 500)
        self.assertLess(fake.state["volume"], 500 + 300)
        self.assertEqual(world.resting, [])
        quotes = len(commands(world, "close")) + len(commands(world, "open")) - 1

        world.clock += 7 * 86400
        fake2 = run(world, ticks=1, params=params, state=dict(fake.state))
        self.assertEqual([name for name, _ in fake2.notes], ["week"])
        self.assertEqual(fake2.notes[0][1]["target"], 500)
        self.assertEqual(fake2.state["volume"], 0)
        self.assertEqual(len(commands(world, "close")) + len(commands(world, "open")) - 1, quotes + 1)

    def test_an_order_left_far_from_the_mid_is_cancelled_and_replaced(self):
        world = funded(World(), each=3120.0)
        fake = run(world, ticks=1, params=self.PARAMS, state=OPEN_STATE)
        first = world.resting[0]["price"]
        world.mark += 100  # 17 bps: the bid it rests on is far behind now
        fake2 = run(world, ticks=1, params=self.PARAMS, state=dict(fake.state))
        self.assertEqual(len(commands(world, "cancel")), 1)
        self.assertEqual(len(world.resting), 1)
        self.assertEqual(world.resting[0]["price"], first + 100)

    def test_nothing_rests_while_hyperliquid_is_refusing_the_hedge(self):
        world = funded(World(), each=3120.0)
        fake = run(world, ticks=1, params=self.PARAMS, state=OPEN_STATE)
        world.fill_resting()
        world.hl_mode = "refuse"
        fake2 = run(world, ticks=1, params=self.PARAMS, state=dict(fake.state))  # two refusals: one short of unwinding
        self.assertEqual(world.resting, [])
        self.assertEqual(len(commands(world, "close")), 1)  # the first order only
        world.hl_mode = "fill"
        run(world, ticks=1, params=self.PARAMS, state=dict(fake2.state))
        self.assertAlmostEqual(world.ondo.size, -world.hl.size)
        self.assertEqual(len(world.resting), 1)

    def test_two_farms_started_together_send_different_sizes(self):
        sizes = []
        for service in (SERVICE, "7c1d2e3f-0000-4000-8000-000000000002"):
            world = funded(World(), each=3120.0)
            run(world, ticks=1, params=self.PARAMS, state=OPEN_STATE, service=service)
            sizes.append(world.resting[0]["size"])
        self.assertNotEqual(sizes[0], sizes[1])

    def test_closing_cancels_the_resting_order_before_it_closes(self):
        world = funded(World(), each=3120.0)
        fake = run(world, ticks=1, params=self.PARAMS, state=OPEN_STATE)
        self.assertEqual(len(world.resting), 1)
        world.ondo.cash -= 400
        fake2 = run(world, ticks=3, params=self.PARAMS, state=dict(fake.state))
        order = [c[0] for c in world.calls if c[0] in ("cancel", "close")]
        self.assertEqual(order[-2:], ["cancel", "close"])
        self.assertEqual((world.ondo.size, world.hl.size, world.resting), (0, 0, []))
        self.assertEqual(fake2.dones[0][0], "closed_loss")


if __name__ == "__main__":
    unittest.main()
