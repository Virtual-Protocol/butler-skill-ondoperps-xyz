"""Each template's `startAmount` (what its Start card proposes) covers what its program deposits."""
import json
import pathlib
import re
import unittest

TEMPLATES = pathlib.Path(__file__).resolve().parent.parent / "templates"


def start_usd(name, params):
    for rule in json.loads((TEMPLATES / name / "recipe.json").read_text())["startAmount"]:
        if params.get(rule["setting"]) is not None:
            return params[rule["setting"]] * rule.get("times", 1)
    return None


class StartAmount(unittest.TestCase):
    def test_every_template_declares_one_from_its_own_numeric_settings(self):
        for path in sorted(TEMPLATES.glob("*/recipe.json")):
            recipe = json.loads(path.read_text())
            with self.subTest(recipe["id"]):
                self.assertTrue(recipe["startAmount"])
                for rule in recipe["startAmount"]:
                    self.assertIn(recipe["params"]["properties"][rule["setting"]]["type"], ("number", "integer"))

    def test_the_hedge_covers_both_venues_deposits(self):
        code = (TEMPLATES / "ondo-delta-neutral" / "duty.py").read_text()
        over = float(re.search(r"^DEPOSIT_OVER = ([\d.]+)", code, re.M).group(1))
        for margin in (50, 100, 2500):
            self.assertGreaterEqual(start_usd("ondo-delta-neutral", {"MARGIN_USD": margin}), 2 * margin * over)

    def test_the_coin_hedge_covers_ondo_and_the_coin(self):
        code = (TEMPLATES / "ondo-coin-hedge" / "duty.py").read_text()
        over = sum(float(re.search(rf"^{name} = ([\d.]+)", code, re.M).group(1)) for name in ("DEPOSIT_OVER", "COIN_OVER"))
        self.assertGreater(start_usd("ondo-coin-hedge", {"MARGIN_USD": 100}), 100 * over)

    def test_a_trade_is_its_deposit_when_one_is_set(self):
        self.assertEqual(start_usd("ondo-trade", {"MARGIN_USD": 20, "DEPOSIT_USD": 60}), 60)
        self.assertAlmostEqual(start_usd("ondo-trade", {"MARGIN_USD": 20}), 20.6)


if __name__ == "__main__":
    unittest.main()
