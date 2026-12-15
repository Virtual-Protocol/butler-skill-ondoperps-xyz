import json
import os
import pathlib
import sys
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE.parent / "scripts"))
import deposit  # noqa: E402
import ondo  # noqa: E402

ADDRESS = "0x" + "ab" * 20
BASE = ["acp", "trade", "--token-in", "usdc", "--amount-in", "50", "--token-out", "usdc", "--chain-out", "1",
        "--recipient", ADDRESS, "--idempotency-key", "op:1:deposit"]


def frontmatter_name():
    for line in (HERE.parent / "SKILL.md").read_text().split("\n"):
        if line.startswith("metadata:"):
            return json.loads(line[len("metadata:"):])["butler"]["portfolio"]["name"]


class BuildTest(unittest.TestCase):
    def test_flag_set_adds_purpose_and_exact_venue_name(self):
        argv = deposit.build("50", ADDRESS, "op:1", {"BUTLER_TRADE_PURPOSE": "1"})
        self.assertEqual(argv, BASE + ["--purpose", "deposit", "--venue", "Ondo Perps"])
        self.assertEqual(argv[-1], frontmatter_name())

    def test_unset_is_the_plain_command(self):
        self.assertEqual(deposit.build("50", ADDRESS, "op:1", {}), BASE)

    def test_other_values_do_not_add_flags(self):
        for value in ("0", "", "true", "2"):
            self.assertEqual(deposit.build("50", ADDRESS, "op:1", {"BUTLER_TRADE_PURPOSE": value}), BASE)

    def test_amount_is_validated(self):
        for bad in ("0", "-5", "abc", "1.005", "nan", "inf", ""):
            with self.assertRaises(ondo.Refused):
                deposit.build(bad, ADDRESS, "op:1", {})

    def test_amount_text_is_plain(self):
        self.assertEqual(deposit.build("50.0", ADDRESS, "op:1", {})[5], "50")
        self.assertEqual(deposit.build("12.50", ADDRESS, "op:1", {})[5], "12.5")

    def test_recipient_is_validated(self):
        for bad in ("", "0x123", "ab" * 20, ADDRESS + "00", "0x" + "zz" * 20, None):
            with self.assertRaises(ondo.Refused):
                deposit.build("50", bad, "op:1", {})

    def test_key_is_validated(self):
        for bad in ("", "a b", "a;b", "x" * 97, None):
            with self.assertRaises(ondo.Refused):
                deposit.build("50", ADDRESS, bad, {})


class MainTest(unittest.TestCase):
    def run_main(self, argv, env, known):
        with mock.patch.dict("os.environ", env, clear=False), \
                mock.patch.object(ondo, "_owner", return_value="0x" + "11" * 20), \
                mock.patch.object(ondo, "deposit_to", return_value=known), \
                mock.patch.object(deposit.subprocess, "run") as run:
            run.return_value.returncode = 0
            code = deposit.main(argv)
        return code, run

    def test_runs_the_built_command_as_separate_argv(self):
        known = [{"chainId": 1, "address": ADDRESS}]
        code, run = self.run_main(["--amount-in", "50", "--recipient", ADDRESS, "--key", "op:1"],
                                  {"BUTLER_TRADE_PURPOSE": "1"}, known)
        self.assertEqual(code, 0)
        self.assertEqual(run.call_args[0][0], BASE + ["--purpose", "deposit", "--venue", "Ondo Perps"])

    def test_unset_runs_the_plain_command(self):
        known = [{"chainId": 1, "address": ADDRESS}]
        env = {k: v for k, v in os.environ.items() if k != "BUTLER_TRADE_PURPOSE"}
        with mock.patch.dict("os.environ", env, clear=True):
            code, run = self.run_main(["--amount-in", "50", "--recipient", ADDRESS, "--key", "op:1"], {}, known)
        self.assertEqual(run.call_args[0][0], BASE)

    def test_an_address_the_plan_never_gave_is_refused(self):
        other = "0x" + "cd" * 20
        code, run = self.run_main(["--amount-in", "50", "--recipient", other, "--key", "op:1"], {},
                                  [{"chainId": 1, "address": ADDRESS}])
        self.assertEqual(code, 1)
        run.assert_not_called()

    def test_a_bad_amount_runs_nothing(self):
        code, run = self.run_main(["--amount-in", "0", "--recipient", ADDRESS, "--key", "op:1"], {}, [])
        self.assertEqual(code, 1)
        run.assert_not_called()

    def test_missing_args_run_nothing(self):
        code, run = self.run_main(["--amount-in", "50"], {}, [])
        self.assertEqual(code, 1)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
