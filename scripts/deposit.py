#!/usr/bin/env python3
import json
import os
import re
import subprocess
import sys
from decimal import Decimal

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ondo  # noqa: E402

SKILL_MD = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "SKILL.md")
KEY_RE = re.compile(r"[A-Za-z0-9:_-]{1,96}")
ADDRESS_RE = re.compile(r"0x[0-9a-fA-F]{40}")
ETHEREUM = 1


def portfolio_name():
    with open(SKILL_MD, encoding="utf-8") as f:
        lines = f.read().split("\n")
    if not lines or lines[0].strip() != "---":
        raise ondo.Refused("SKILL.md has no frontmatter")
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line.startswith("metadata:"):
            name = json.loads(line[len("metadata:"):])["butler"]["portfolio"]["name"]
            if isinstance(name, str) and name.strip():
                return name
            break
    raise ondo.Refused("SKILL.md frontmatter has no metadata.butler.portfolio.name")


def build(amount, recipient, key, env=None):
    env = os.environ if env is None else env
    usdc = ondo._positive(amount, "--amount-in")
    if usdc != round(usdc, 2):
        raise ondo.Refused("give --amount-in in dollars and cents")
    if not ADDRESS_RE.fullmatch(str(recipient or "")):
        raise ondo.Refused("--recipient must be the 0x deposit address from this turn's deposit-plan")
    if not KEY_RE.fullmatch(str(key or "")):
        raise ondo.Refused("--key must match ^[A-Za-z0-9:_-]{1,96}$")
    argv = ["acp", "trade", "--token-in", "usdc", "--amount-in", ondo._text(usdc), "--token-out", "usdc",
            "--chain-out", str(ETHEREUM), "--recipient", recipient, "--idempotency-key", f"{key}:deposit"]
    if env.get("BUTLER_TRADE_PURPOSE") == "1":
        argv += ["--purpose", "deposit", "--venue", portfolio_name()]
    return argv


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
