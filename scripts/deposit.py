#!/usr/bin/env python3
import os
import re
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ondo  # noqa: E402

KEY_RE = re.compile(r"[A-Za-z0-9:_-]{1,96}")
ADDRESS_RE = re.compile(r"0x[0-9a-fA-F]{40}")
ETHEREUM = 1


def build(amount, recipient, key, env=None):
    env = os.environ if env is None else env
    usdc = ondo._positive(amount, "--amount-in")
    if usdc != round(usdc, 2):
        raise ondo.Refused("give --amount-in in dollars and cents")
    if not ADDRESS_RE.fullmatch(str(recipient or "")):
        raise ondo.Refused("--recipient must be the 0x deposit address from this turn's deposit-plan")
    if not KEY_RE.fullmatch(str(key or "")):
        raise ondo.Refused("--key must match ^[A-Za-z0-9:_-]{1,96}$")
    return ondo.deposit_argv(ondo._text(usdc), ETHEREUM, recipient, f"{key}:deposit", env)


def known_address(recipient):
    owner = ondo._owner(None)
    known = [r["address"].lower() for r in ondo.deposit_to(owner) if r["chainId"] == ETHEREUM]
    if recipient.lower() not in known:
        raise ondo.Refused("--recipient is not the deposit address `deposit-plan` gave this wallet; "
                           "run deposit-plan again and use its depositAddress. Nothing was sent")


def main(argv):
    try:
        args = {}
        rest = list(argv)
        while rest:
            flag = rest.pop(0)
            if flag not in ("--amount-in", "--recipient", "--key") or not rest:
                raise ondo.Refused("usage: deposit.py --amount-in <USDC> --recipient <depositAddress> --key <KEY>")
            args[flag] = rest.pop(0)
        if len(args) != 3:
            raise ondo.Refused("usage: deposit.py --amount-in <USDC> --recipient <depositAddress> --key <KEY>")
        command = build(args["--amount-in"], args["--recipient"], args["--key"])
        known_address(args["--recipient"])
    except ondo.Refused as e:
        sys.stderr.write(f"error: {e}\n")
        return 1
    try:
        return subprocess.run(command).returncode
    except FileNotFoundError:
        sys.stderr.write("error: this butler has no `acp` command; nothing was done\n")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
