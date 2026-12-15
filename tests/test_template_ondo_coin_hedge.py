"""`templates/ondo-coin-hedge/duty.py` against a stand-in `bevo`, a scripted Ondo helper and a
small wallet.

Each test runs the program to the end of its ticks, or to `bevo.done()`, and reads what it sent and
what Ondo and the wallet hold afterwards. The stand-in Ondo account keeps a signed position, an
entry price and cash, so a move in the mark shows in its worth the way it does at the venue. The
wallet charges half a percent on every swap, and can show a swap late, as the real balances do.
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

from duty_words import LanguageChecks, Said, run_duty

ROOT = pathlib.Path(__file__).resolve().parents[1]
DUTY = ROOT / "templates" / "ondo-coin-hedge" / "duty.py"
RECIPE = json.loads((ROOT / "templates" / "ondo-coin-hedge" / "recipe.json").read_text())
SERVICE = "0b6f6a51-8a7e-4c39-9a2c-9d1c1f6f0c11"
STEP = 0.0001
CBBTC = "0xcbB7C0000aB88B473b1f5aFd9ef808440eed33Bf"
SWAP_FEE = 0.005
DAY = 86400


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


class Leg:
    """The Ondo account: cash, a signed position (+ is long) and its entry price."""

    def __init__(self):
        self.cash, self.size, self.entry = 0.0, 0.0, None

    def worth(self, mark):
        return self.cash + (self.size * (mark - self.entry) if self.size else 0)

    def fill(self, delta, price):
        if self.size == 0:
            self.size, self.entry = round(delta, 8), price
            return
        closed = math.copysign(min(abs(delta), abs(self.size)), self.size)
        self.cash += closed * (price - self.entry)
        self.size = round(self.size + delta, 8)
        if self.size == 0:
            self.entry = None


class World:
    """Ondo behind the helper's commands, and the duty's wallet behind `bevo.balance()`,
    `bevo.holding()` and the swaps `bevo.orders` sends."""

    def __init__(self, mark=60000.0, ready_steps=(), scope="duty", usdc=210.0, market="BTC"):
        self.mark, self.clock, self.scope, self.market = mark, 1_800_000_000.0, scope, market
        # What a buy names, what a sell names and the wallet's pin: ETH is traded by its symbol.
        self.buys, self.sells, self.pin = (CBBTC, CBBTC.lower(), CBBTC + ":8453") if market == "BTC" else ("ETH", "ETH", "native:8453")
        self.ondo = Leg()
        self.usdc, self.coin = usdc, 0.0      # what the wallet really holds
        self.shown = None                     # what its balances still say, while a swap has not shown
        self.lag_s, self.cash_shows_first = 0, False
        self.wallet_readable = True
        self.ready_steps = list(ready_steps)  # what `ready` answers, in turn, before Ondo's credit
        self.credited = False
        self.calls, self.script = [], {}
        self.swap_mode = "fill"               # fill, refuse, or stuck (placed and never settled)
        self.funding = {}                     # hours asked -> sumPct; anything else pays shorts
        self.paid = 0.0                       # funding the short has received; None: Ondo does not say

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

    def do_ready(self, a):
        out = {"ok": True, "walletScope": self.scope}
        if self.ready_steps:
            return Result(0, {"status": self.ready_steps.pop(0), **out})
        if not self.credited:
            self.credited = True
            self.usdc -= float(a["--deposit"])
            self.ondo.cash += float(a["--deposit"]) * 0.995
        return Result(0, {"status": "ready", **out})

    def do_account(self, a):
        positions = []
        if self.ondo.size:
            positions.append({"market": self.market + "-USD.P", "side": "long" if self.ondo.size > 0 else "short",
                              "size": self.ondo.size, "markPrice": self.mark,
                              **({} if self.paid is None else {"fundingUsd": self.paid})})
        return Result(0, {"ok": True, "exists": True, "equityUsd": round(self.ondo.worth(self.mark), 2),
                          "positions": positions})

    def do_funding(self, a):
        assert a["--market"] == self.market, a
        return Result(0, {"ok": True, "market": self.market + "-USD.P", "hours": int(a["--hours"]),
                          "sumPct": self.funding.get(int(a["--hours"]), 0.05)})

    def do_open(self, a):
        assert (a["--side"], a["--leverage"]) == ("short", "1"), a
        size = math.floor(float(a["--margin"]) / self.mark / STEP) * STEP
        self.ondo.fill(-size, self.mark)
        return Result(0, {"ok": True, "done": True, "status": "filled", "filledSize": size})

    def do_close(self, a):
        self.ondo.fill(-self.ondo.size, self.mark)
        return Result(0, {"ok": True, "done": True, "status": "filled"})

    # ---- the wallet ----

    def balances(self):
        """(USDC, coin) as the wallet's balances answer them now."""
        if self.shown and self.clock < self.shown["until"]:
            return (self.usdc if self.cash_shows_first else self.shown["usdc"]), self.shown["coin"]
        self.shown = None
        return self.usdc, self.coin

    def swap(self, argv):
        a = args_of(argv[1:])
        if self.lag_s:
            self.shown = {"usdc": self.usdc, "coin": self.coin, "until": self.clock + self.lag_s}
        if a["--token-in"] == "usdc":
            assert (a["--chain-in"], a["--token-out"], a["--chain-out"]) == ("8453", self.buys, "8453"), a
            spend = float(a["--amount-in"])
            assert 2 <= spend <= self.usdc + 1e-9, a
            self.usdc -= spend
            self.coin += spend * (1 - SWAP_FEE) / self.mark
        else:
            assert (a["--token-in"], a["--chain-in"], a["--token-out"], a["--chain-out"]) == \
                (self.sells, "8453", "usdc", "8453"), a
            amount = float(a["--amount-in"])
            assert 0 < amount <= self.coin + 1e-12, a
            self.coin = max(0.0, self.coin - amount)
            self.usdc += amount * self.mark * (1 - SWAP_FEE)


class Orders:
    def __init__(self, world):
        self.world, self.placed, self.out, self.finished, self.approval = world, [], [], [], 0

    def place(self, ref, argv):
        assert "--idempotency-key" not in argv and all(isinstance(word, str) for word in argv), argv
        assert argv[:2] == ["acp", "trade"], argv
        if ref in [r for r, _ in self.placed]:
            return "known"
        self.placed.append((ref, argv))
        if self.world.swap_mode == "stuck":
            self.out.append(ref)
        elif self.world.swap_mode == "refuse":
            self.finished.append(types.SimpleNamespace(ref=ref, fate="refused", reason="no route"))
        else:
            self.world.swap(argv)
            self.finished.append(types.SimpleNamespace(ref=ref, fate="bought", reason=None))
        return "placed"

    def settle(self, wait=60):
        done, self.finished = self.finished, []
        return done

    @property
    def open(self):
        return types.SimpleNamespace(placed=len(self.out), approval=self.approval, queued=0)


class Holding:
    def __init__(self, amount, price, readable, token):
        self.amount, self.price_usd, self.readable = amount, price, readable
        self.trade_token, self.trade_chain = token, "8453"

    def __bool__(self):
        return self.readable


class FakeBevo(Said, types.ModuleType):
    Done = Done

    def __init__(self, world, ticks, state, each_tick, service):
        super().__init__("bevo")
        self.init_said()
        self.SERVICE_ID = service
        self.world, self.n_ticks, self.state, self.each_tick = world, ticks, state, each_tick
        self.orders = Orders(world)
        world.bevo = self  # so a test's each_tick can reach what the program has sent so far
        self.notes, self.statuses, self.fails, self.logs, self.dones = [], [], [], [], []
        self.quiet = []  # the notes sent with no push, kept apart from the ones that reach the owner's phone

    def run(self, argv, timeout=300):
        assert argv[0] == "python3" and argv[1].endswith("/ondo.py"), argv
        return self.world.answer(list(argv[2:]))

    def balance(self):
        return types.SimpleNamespace(cash_usd=self.world.balances()[0] if self.world.wallet_readable else None)

    def holding(self, pin):
        assert pin == self.world.pin, pin
        return Holding(self.world.balances()[1], self.world.mark, self.world.wallet_readable, self.world.sells)

    def pin(self, pin):
        assert pin == self.world.pin, pin
        return self.world.buys, "8453"

    def ticks(self):
        for i in range(self.n_ticks):
            self.world.clock += 60
            if self.each_tick:
                self.each_tick(i, self.world)
            yield object()

    def status(self, name, **values):
        assert name in RECIPE["status"], name
        self.statuses.append((name, values))

    def fail(self, reason):
        self.fails.append(reason)

    def log(self, line):
        self.logs.append(line)


PARAMS = {"MARKET": "BTC", "MARGIN_USD": 100}
OPEN_STATE = {"phase": "run"}  # funded and past setup, nothing opened yet


def funded(world):
    """Past setup: 105 went to Ondo and the rest of a 210 funding card is in the wallet."""
    world.ondo.cash, world.usdc, world.credited = 104.0, 105.0, True
    return world


def run(world, ticks=3, params=None, state=None, each_tick=None, helper=True, service=SERVICE, locale=None):
    with tempfile.TemporaryDirectory() as scripts:
        if helper:
            (pathlib.Path(scripts) / "ondo.py").write_text("")
        fake = FakeBevo(world, ticks, dict(state or {}), each_tick, service)
        fake.locale = locale
        settings = {"ONDO_SCRIPTS": scripts, **PARAMS, **(params or {})}
        old_bevo, saved = sys.modules.get("bevo"), os.environ.get("PARAMS")
        sys.modules["bevo"] = fake
        os.environ["PARAMS"] = json.dumps(settings)
        try:
            with mock.patch("time.time", lambda: world.clock):
                run_duty(DUTY, fake)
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


def swaps(fake):
    return [argv for _, argv in fake.orders.placed]


def opened(world=None, ticks=2):
    """A hedge that is open and showing: short on Ondo, the coin in the wallet."""
    world = funded(world or World())
    fake = run(world, ticks=ticks, state=OPEN_STATE)
    assert fake.dones == [] and world.ondo.size < 0 and world.coin > 0, (fake.dones, world.ondo.size, world.coin)
    return world, fake


class SetupTest(unittest.TestCase):
    def test_it_funds_ondo_shorts_it_and_buys_the_same_amount_of_the_coin(self):
        world = World(ready_steps=["signing_in", "bridging", "crediting"])
        fake = run(world, ticks=6)
        self.assertEqual(fake.dones, [])
        ready = args_of(commands(world, "ready")[0])
        self.assertEqual((ready["--need"], ready["--deposit"]), ("100.2", "105"))
        self.assertIn("--accept-terms", ready)
        self.assertEqual(ready["--key"], "ch:%s:setup" % SERVICE)
        self.assertEqual(len(commands(world, "open")), 1)
        self.assertAlmostEqual(world.ondo.size, -0.0016)
        # One buy, in dollars, from Base: the short's value at Ondo's price.
        self.assertEqual(swaps(fake), [["acp", "trade", "--token-in", "usdc", "--amount-in", "96", "--chain-in", "8453",
                                        "--token-out", CBBTC, "--chain-out", "8453"]])
        self.assertAlmostEqual(world.coin, 0.0016 * (1 - SWAP_FEE))
        self.assertEqual([name for name, _ in fake.notes], ["opened"])
        self.assertEqual(fake.notes[0][1], {"size": 0.0016, "price": 60000.0, "position": 96.0})
        # The half percent the coin's swap cost is all the hedge has made so far.
        self.assertEqual(fake.statuses[-1], ("holding", {"funding": 0.0, "result": -0.48}))
        self.assertEqual(fake.fails, [])

    def test_ondo_orders_carry_keys_of_their_own_under_64_characters(self):
        world, _ = opened()
        keys = [args_of(c)["--key"] for c in world.calls if "--key" in c]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertTrue(all(len(k) <= 64 and k.startswith("ch:%s:" % SERVICE) for k in keys), keys)

    def test_nothing_opens_until_ondo_has_credited_the_deposit(self):
        world = World(ready_steps=["crediting"] * 9)
        fake = run(world, ticks=4)
        self.assertEqual((commands(world, "open"), swaps(fake)), ([], []))
        self.assertEqual(fake.statuses[-1][0], "funding")

    def test_a_deposit_that_never_credits_ends_it_with_nothing_opened(self):
        world = World(ready_steps=["crediting"] * 400)
        fake = run(world, ticks=185)
        self.assertEqual(fake.dones[0][0], "ondo_unfunded")
        self.assertEqual(commands(world, "open"), [])

    def test_a_wallet_short_of_the_coins_dollars_ends_it_before_anything_opens(self):
        world = World(usdc=150.0)
        fake = run(world, ticks=2)
        self.assertEqual(fake.dones, [("wallet_short", {"have": 45.0, "need": 101.0})])
        self.assertEqual((commands(world, "open"), swaps(fake)), ([], []))

    def test_a_wallet_that_does_not_sign_by_itself_or_the_main_wallet_ends_it(self):
        fake = run(World(ready_steps=["deposit_card"]), ticks=1)
        self.assertEqual(fake.dones, [("own_wallet", {})])
        fake = run(World(scope="main"), ticks=1)
        self.assertEqual(fake.dones, [("own_wallet", {})])

    def test_bad_settings_end_before_anything_is_sent(self):
        for params, word in (({"MARKET": "NVDA"}, "MARKET"), ({"MARGIN_USD": 10}, "MARGIN_USD"),
                             ({"MAX_LOSS_PCT": 0}, "MAX_LOSS_PCT"), ({"RUN_DAYS": 0}, "RUN_DAYS"),
                             ({"FUNDING_WARN_DAYS": 0}, "FUNDING_WARN_DAYS"),
                             ({"FUNDING_CLOSE_DAYS": 50}, "FUNDING_CLOSE_DAYS")):
            world = World()
            fake = run(world, params=params)
            self.assertEqual(fake.dones[0][0], "bad_settings", params)
            self.assertIn(word, fake.dones[0][1]["why"])
            self.assertEqual(world.calls, [])
        fake = run(World(), helper=False)
        self.assertIn("helper", fake.dones[0][1]["why"])


class OpeningTest(unittest.TestCase):
    def test_it_waits_while_shorts_are_paying_and_opens_once_they_are_paid(self):
        world = funded(World())
        world.funding[72] = -0.03

        def hourly(i, w):
            w.clock += 3540

        fake = run(world, ticks=30, state=OPEN_STATE, each_tick=hourly)
        self.assertEqual((commands(world, "open"), swaps(fake)), ([], []))
        self.assertEqual(fake.statuses[-1][0], "waiting")
        self.assertEqual(fake.notes, [("funding_wait", {"pct": 0.03, "hours": 72})])  # told once, after a day
        self.assertEqual(fake.dones, [])

        world.funding[72] = 0.02
        world.clock += 700
        fake2 = run(world, ticks=1, state=dict(fake.state))
        self.assertEqual(len(commands(world, "open")), 1)
        self.assertEqual(len(swaps(fake2)), 1)

    def test_funding_that_cannot_be_read_opens_nothing(self):
        world = funded(World())
        world.script["funding"] = [Result(2)] * 5
        fake = run(world, ticks=3, state=OPEN_STATE)
        self.assertEqual(commands(world, "open"), [])
        self.assertEqual(len(commands(world, "funding")), 1)  # asked again only after ten minutes

    def test_an_open_that_fills_nothing_gives_up_after_five_tries(self):
        world = funded(World())
        world.script["open"] = [Result(1, stderr="error: nothing would fill inside 0.5%. Nothing was sent")] * 9
        fake = run(world, ticks=8, state=OPEN_STATE)
        self.assertEqual(fake.dones[0][0], "open_failed")
        self.assertIn("nothing would fill", fake.dones[0][1]["why"])
        self.assertEqual(swaps(fake), [])


class HedgeTest(unittest.TestCase):
    def test_a_swap_that_has_not_shown_yet_is_not_bought_twice_or_counted_as_a_loss(self):
        for cash_first in (False, True):
            world = funded(World())
            world.lag_s, world.cash_shows_first = 200, cash_first
            fake = run(world, ticks=6, state=OPEN_STATE)
            self.assertEqual(len(swaps(fake)), 1, cash_first)
            self.assertEqual((fake.dones, fake.fails), ([], []), cash_first)
            self.assertEqual([name for name, _ in fake.notes], ["opened"], cash_first)
            self.assertLess(world.ondo.size, 0)

    def test_nothing_more_is_swapped_while_a_swap_is_still_out(self):
        world = funded(World())
        world.swap_mode = "stuck"
        fake = run(world, ticks=4, state=OPEN_STATE)
        self.assertEqual(len(swaps(fake)), 1)
        self.assertEqual(len(commands(world, "open")), 1)
        self.assertEqual(fake.statuses[-1][0], "unclear")

    def test_three_refused_buys_close_the_ondo_short_too(self):
        world = funded(World())
        world.swap_mode = "refuse"
        fake = run(world, ticks=6, state=OPEN_STATE)
        self.assertEqual(len(swaps(fake)), 3)
        self.assertEqual(fake.dones[0][0], "closed_unhedged")
        self.assertEqual(fake.dones[0][1]["why"], "no route")
        self.assertEqual((world.ondo.size, world.coin), (0, 0))

    def test_an_unreadable_wallet_is_never_taken_for_an_empty_one(self):
        world, first = opened()
        world.wallet_readable = False
        fake = run(world, ticks=3, state=dict(first.state))
        self.assertEqual((swaps(fake), commands(world, "close"), fake.dones), ([], [], []))
        self.assertEqual(fake.statuses[-1][0], "unclear")

    def test_eth_is_bought_and_sold_by_its_symbol(self):
        world = funded(World(mark=2000.0, market="ETH"))
        first = run(world, ticks=2, state=OPEN_STATE, params={"MARKET": "ETH"})
        self.assertEqual(swaps(first)[0][-4:], ["--token-out", "ETH", "--chain-out", "8453"])
        self.assertAlmostEqual(world.coin, -world.ondo.size * (1 - SWAP_FEE))
        world.ondo.cash -= 10
        fake = run(world, ticks=3, state=dict(first.state), params={"MARKET": "ETH"})
        self.assertEqual(fake.dones[0][0], "closed_loss")
        self.assertEqual(swaps(fake)[-1][2:6], ["--token-in", "ETH", "--chain-in", "8453"])
        self.assertEqual((world.ondo.size, world.coin), (0, 0))

    def test_coin_held_beyond_the_short_is_sold_back(self):
        world, first = opened()
        world.ondo.fill(0.0008, world.mark)  # half the short closed at Ondo, by someone else
        fake = run(world, ticks=2, state=dict(first.state))
        sells = [a for a in swaps(fake) if a[3] != "usdc"]
        self.assertEqual(len(sells), 1)
        self.assertAlmostEqual(world.coin, 0.0008, places=6)
        self.assertEqual(fake.dones, [])

    def test_a_sliver_left_unbought_for_want_of_usdc_is_left_alone(self):
        world = funded(World())
        world.usdc = 101.0
        fake = run(world, ticks=4, state=OPEN_STATE, params={"MARGIN_USD": 100})
        self.assertEqual(len(swaps(fake)), 1)
        self.assertEqual(fake.dones, [])


class ExitTest(unittest.TestCase):
    def test_a_rise_of_half_closes_both_sides_and_the_coin_covers_the_short(self):
        world, first = opened()
        world.mark = 90000.0
        fake = run(world, ticks=3, state=dict(first.state))
        self.assertEqual(fake.dones[0][0], "closed_rose")
        self.assertEqual((world.ondo.size, world.coin), (0, 0))
        order = [c[0] for c in world.calls if c[0] in ("open", "close")]
        self.assertEqual(order, ["open", "close"])
        self.assertEqual(swaps(fake)[-1][2:8], ["--token-in", CBBTC.lower(), "--chain-in", "8453", "--amount-in", "0.001592"])
        # The short lost 48 and the coin gained about as much: only the swaps' fees are gone.
        self.assertAlmostEqual(fake.dones[0][1]["result"], -1.2, delta=0.3)
        self.assertAlmostEqual(fake.dones[0][1]["value"], world.ondo.cash + world.usdc, places=2)

    def test_a_fall_closes_nothing(self):
        world, first = opened()
        world.mark = 24000.0
        fake = run(world, ticks=3, state=dict(first.state))
        self.assertEqual((fake.dones, commands(world, "close")), ([], []))
        self.assertEqual(fake.statuses[-1][0], "holding")

    def test_the_loss_limit_counts_ondo_the_cash_and_the_coin_together(self):
        world, first = opened()
        world.ondo.cash -= 5  # under 3% of the 209 it started with
        fake = run(world, ticks=2, state=dict(first.state))
        self.assertEqual(fake.dones, [])
        world.ondo.cash -= 3
        fake2 = run(world, ticks=3, state=dict(fake.state))
        self.assertEqual(fake2.dones[0][0], "closed_loss")
        self.assertEqual(fake2.dones[0][1]["limit"], 3)
        self.assertEqual((world.ondo.size, world.coin), (0, 0))

    def test_it_closes_after_run_days_counted_from_the_open(self):
        world, first = opened()
        world.clock += 2 * DAY
        fake = run(world, ticks=3, state=dict(first.state), params={"RUN_DAYS": 3})
        self.assertEqual(fake.dones, [])
        world.clock += DAY
        fake2 = run(world, ticks=3, state=dict(fake.state), params={"RUN_DAYS": 3})
        self.assertEqual(fake2.dones[0][0], "closed_time")

    def test_an_ondo_short_that_is_gone_has_its_coin_sold(self):
        world, first = opened()
        world.ondo.fill(-world.ondo.size, world.mark)
        fake = run(world, ticks=3, state=dict(first.state))
        self.assertEqual(fake.dones[0][0], "closed_gone")
        self.assertEqual(world.coin, 0)
        self.assertEqual(commands(world, "close"), [])

    def test_it_never_finishes_with_the_coin_unsold_and_counts_the_sale_once_it_shows(self):
        world, first = opened()
        world.ondo.cash -= 10
        world.swap_mode = "refuse"
        fake = run(world, ticks=11, state=dict(first.state))
        self.assertEqual(fake.dones, [])
        self.assertEqual(world.ondo.size, 0)
        self.assertGreater(world.coin, 0)
        self.assertTrue(any("still closing" in f for f in fake.fails), fake.fails)

        world.swap_mode, world.lag_s = "fill", 150
        fake2 = run(world, ticks=5, state=dict(fake.state))
        self.assertEqual(fake2.dones[0][0], "closed_loss")
        self.assertEqual(world.coin, 0)
        self.assertAlmostEqual(fake2.dones[0][1]["value"], world.ondo.cash + world.usdc, places=2)


class ReportTest(unittest.TestCase):
    def paid(self, world, usd):
        world.paid += usd
        world.ondo.cash += usd

    def test_the_status_line_carries_the_funding_received_and_the_result_against_the_start(self):
        world, first = opened()
        self.paid(world, 0.37)
        fake = run(world, ticks=1, state=dict(first.state))
        self.assertEqual(fake.statuses[-1], ("holding", {"funding": 0.37, "result": -0.11}))
        self.paid(world, 2.0)
        fake = run(world, ticks=1, state=dict(fake.state))
        self.assertEqual(fake.statuses[-1], ("holding", {"funding": 2.37, "result": 1.89}))

    def test_funding_under_a_dollar_keeps_four_places(self):
        world, first = opened()
        self.paid(world, 0.0123)
        fake = run(world, ticks=1, state=dict(first.state))
        self.assertEqual(fake.statuses[-1][1]["funding"], 0.0123)

    def test_butlers_record_gets_the_figures_once_an_hour_not_every_minute(self):
        world, first = opened()
        self.assertEqual(len([line for line in first.logs if line.startswith("holding:")]), 1)
        self.paid(world, 0.37)
        fake = run(world, ticks=130, state=dict(first.state))
        lines = [line for line in fake.logs if line.startswith("holding:")]
        self.assertEqual(len(lines), 2)
        self.assertIn("short 0.0016 BTC on Ondo", lines[-1])
        self.assertIn("funding received since it opened: $0.37", lines[-1])
        self.assertIn("the duty holds $208.89, $-0.11 against the $209.0 it started with", lines[-1])

    def test_the_owner_gets_a_quiet_line_once_a_day(self):
        world, first = opened()
        self.paid(world, 0.37)

        def hourly(i, w):
            w.clock += 3540

        early = run(world, ticks=10, state=dict(first.state), each_tick=hourly)
        self.assertEqual((first.quiet, early.quiet), ([], []))  # nothing on the day it opened
        fake = run(world, ticks=40, state=dict(early.state), each_tick=hourly)
        self.assertEqual(fake.quiet, [("daily", {"days": 1, "funding": 0.37, "value": 208.89, "result": -0.11}),
                                      ("daily", {"days": 2, "funding": 0.37, "value": 208.89, "result": -0.11})])
        self.assertEqual(fake.notes, [])

    def test_funding_ondo_does_not_report_is_left_out_and_never_shown_as_zero(self):
        world, first = opened()
        world.paid = None

        def hourly(i, w):
            w.clock += 3540

        fake = run(world, ticks=30, state=dict(first.state), each_tick=hourly)
        self.assertEqual(fake.statuses[-1], ("holding", {"funding": None, "result": -0.48}))
        self.assertEqual(fake.quiet, [])
        self.assertIn("funding received since it opened: not readable", fake.logs[-1])

    def test_a_swap_that_has_not_shown_yet_keeps_the_last_figures_on_the_line(self):
        world = funded(World())
        world.lag_s = 300  # the coin's buy takes five minutes to show in the wallet
        fake = run(world, ticks=3, state=OPEN_STATE)
        self.assertEqual(len(swaps(fake)), 1)
        holding = [values for name, values in fake.statuses if name == "holding"]
        self.assertEqual(holding, [{"funding": 0.0, "result": 0.0}] * 4)


class FundingTest(unittest.TestCase):
    def days(self, world, first, n, params=None):
        def daily(i, w):
            w.clock += DAY - 60

        return run(world, ticks=n, state=dict(first.state), each_tick=daily, params=params)

    def test_a_bad_day_or_week_changes_nothing(self):
        world, first = opened()
        world.funding.update({336: -0.2, 672: -0.2})
        fake = self.days(world, first, 12)
        self.assertEqual((fake.notes, fake.dones, commands(world, "close")), ([], [], []))
        self.assertEqual(commands(world, "funding")[1:], [])  # nothing is even asked before 14 days are held

    def test_two_weeks_against_the_short_tells_the_owner_once_and_four_weeks_close_it(self):
        world, first = opened()
        world.funding[336] = -0.25
        fake = self.days(world, first, 20)
        self.assertEqual([name for name, _ in fake.notes], ["funding_warn"])
        self.assertEqual(fake.notes[0][1], {"days": 14, "pct": 0.25, "paid": 0.24, "close_days": 28})
        self.assertEqual(fake.dones, [])

        world.funding[672] = -0.1
        fake2 = self.days(world, fake, 12)
        self.assertEqual(fake2.dones[0][0], "closed_funding")
        self.assertEqual(fake2.dones[0][1]["days"], 28)
        self.assertEqual((world.ondo.size, world.coin), (0, 0))

    def test_a_warning_is_given_again_only_after_funding_has_recovered(self):
        world, first = opened()
        world.funding[336] = -0.25
        fake = self.days(world, first, 16)
        world.funding[336] = 0.1
        fake2 = self.days(world, fake, 2)
        world.funding[336] = -0.4
        fake3 = self.days(world, fake2, 2)
        self.assertEqual([len(f.notes) for f in (fake, fake2, fake3)], [1, 0, 1])

    def test_with_close_days_zero_it_warns_and_stays_open(self):
        world, first = opened()
        world.funding.update({336: -0.25, 672: -0.5})
        fake = self.days(world, first, 40, params={"FUNDING_CLOSE_DAYS": 0})
        self.assertEqual([name for name, _ in fake.notes], ["funding_warn_open"])
        self.assertEqual(fake.dones, [])

    def test_funding_is_read_a_few_times_a_day_not_every_tick(self):
        world, first = opened()
        world.clock += 15 * DAY
        fake = run(world, ticks=30, state=dict(first.state))
        self.assertEqual(len(commands(world, "funding")), 2)  # the one before opening, and one check since


class Languages(LanguageChecks, unittest.TestCase):
    """Every note in en, ko and zh from duty.py's own table, in the chat's language as filed, else
    the owner's app language."""

    DUTY = DUTY
    RECIPE_PATH = ROOT / "templates" / "ondo-coin-hedge" / "recipe.json"

    def test_english_unless_asked(self):
        _, fake = opened()
        self.assertEqual(fake.texts, ["Hedge open: short 0.0016 BTC on Ondo near $60,000 and the same amount of the coin "
                                      "in this duty's wallet · $96 a side · funding and Ondo's rewards arrive in the "
                                      "Ondo account"])
        self.assertEqual(fake.pushes, ["Hedge open on Ondo"])

    def test_korean_as_filed(self):
        world = funded(World())
        world.funding[72] = -0.03

        def hourly(i, w):
            w.clock += 3540

        fake = run(world, ticks=30, state=OPEN_STATE, each_tick=hourly, params={"LANGUAGE": "ko"})
        self.assertEqual(fake.texts, ["아직 진입하지 않았어요: 지난 72시간 동안 Ondo에서 숏이 펀딩비로 0.03%를 냈고, "
                                      "이 임무는 숏이 펀딩비를 받을 때만 진입해요 · 계속 확인할게요"])
        self.assertEqual(fake.pushes, ["진입 대기 중"])

    def test_chinese_from_the_app_language_with_a_signed_result(self):
        world, first = opened()
        world.ondo.cash -= 8
        fake = run(world, ticks=3, state=dict(first.state), locale="zh")
        self.assertEqual(fake.summaries, ["已在你设定的 3% 亏损上限处平掉两边 · 此任务共有 $200.04，较开始时 -$8.96 · "
                                          "删除此任务即可把资金转回"])


if __name__ == "__main__":
    unittest.main()
