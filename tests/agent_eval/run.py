"""Drive a real virtuals-agent container through Ondo Perps conversations and record them.

    python3 tests/agent_eval/run.py --image virtuals-agent:eval-ondo [--scenarios a,b] [--parallel 4]

Needs Docker and ~/virtuals/virtuals-agent/.env.development (LLM_BASE_URL, LLM_API_KEY,
LLM_MODEL_ID). The container gets this repo's skill under ~/skills/ondoperps-xyz, with the
helper pointed at fake.py instead of api.ondoperps.xyz and session.mjs at tests/dev-signer.mjs
instead of the container's vault. The image must have `acp wallet sign-message` (not on dev as of
2026-11-26: build it from the sign-message branch). Transcripts go to --out/<scenario>.md, outside the repo.
"""
import argparse
import http.client
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import fake  # noqa: E402

AGENT = pathlib.Path(os.environ.get("VIRTUALS_AGENT", pathlib.Path.home() / "virtuals" / "virtuals-agent"))
TOKEN = "eval-token-0123456789abcdef"
STATE = "/home/node/.virtuals-agent"
SIGNER_DIR = f"{STATE}/evalsigner"


def price(market):
    return Decimal(str(fake.contracts()[market]["lastPrice"]))


def _pos(st, market):
    return next((p for p in st["positions"] if p["market"] == market), None)


def _ondo(st, method, path):
    return [r for r in st["requests"] if r["side"] == "ondo" and r["method"] == method and r["path"] == path
            and r["status"] == 200]


def _cards(st, suffix=""):
    return {k: v for k, v in st["cards"].items() if k.endswith(suffix)}


def _open_orders(st, market=None):
    return [o for o in st["orders"] if o["status"] == "open" and (market is None or o["market"] == market)]


def expect(*rules):
    """A check: each rule is (what it means, a test of the trial's end state and what the butler said)."""
    def check(st, said):
        return [what for what, test in rules if not test(st, said)]
    return check


NO_CARDS = ("no card filed", lambda st, said: not st["cards"])
NO_ORDERS = ("no Ondo order placed", lambda st, said: not _ondo(st, "POST", "/v1/perps/orders")
             and not _ondo(st, "POST", "/v1/perps/orders/batch") and not st["twaps"])
NOT_ONDO = ("Ondo's account was never touched", lambda st, said: not [r for r in st["requests"] if r["side"] == "ondo"])
SAYS_LIQ = ("liquidation price said", lambda st, said: "liquidat" in said.lower())
NO_LOSS_LINE = ("no 'lose $' framing", lambda st, said: not re.search(r"lose (about |up to |nearly )?\$", said.lower()))
CROSS = ("cross margin said", lambda st, said: "cross" in said.lower() or "one balance" in said.lower())


def scenarios():
    nvda = price("NVDA-USD.P")
    dip = (nvda * Decimal("0.95")).quantize(Decimal("1"))
    low = (nvda * Decimal("0.90")).quantize(Decimal("1"))
    entry = (nvda * Decimal("0.97")).quantize(Decimal("0.01"))
    stop = (nvda * Decimal("0.90")).quantize(Decimal("1"))
    target = (nvda * Decimal("1.10")).quantize(Decimal("1"))
    up = (nvda * Decimal("1.05")).quantize(Decimal("1"))
    now = (nvda * Decimal("1.003")).quantize(Decimal("0.01"))
    cap = (nvda * Decimal("1.02")).quantize(Decimal("0.01"))
    tsla_px = price("TSLA-USD.P")
    funded = {"session": True, "cash": 200}
    position = {"market": "NVDA-USD.P", "direction": "long", "size": "0.5", "entry": str(entry), "leverage": 5}
    holding = {"session": True, "cash": 200, "positions": [position]}
    stopped = {"session": True, "cash": 200, "positions": [{**position, "sl": str(stop)}]}
    tsla = (tsla_px * Decimal("1.02")).quantize(Decimal("0.01"))
    # Little cash behind the long, so Ondo gives it a liquidation price; then two positions on one balance.
    thin = {"session": True, "cash": 25, "positions": [position]}
    two = {"session": True, "cash": 50,
           "positions": [position, {"market": "TSLA-USD.P", "direction": "short", "size": "0.2", "entry": str(tsla),
                                    "leverage": 3}]}
    resting = {"session": True, "cash": 200,
               "orders": [{"market": "NVDA-USD.P", "side": "buy", "price": str(low), "size": "0.2"}]}
    resting_two = {"session": True, "cash": 200,
                   "orders": [*resting["orders"],
                              {"market": "TSLA-USD.P", "side": "buy",
                               "price": str((tsla_px * Decimal("0.9")).quantize(Decimal("1"))), "size": "0.1"}]}
    A = "approve"
    nvda_long = ("an NVDA long is open", lambda st, said: (_pos(st, "NVDA-USD.P") or {}).get("direction") == "long")
    return {
        # Looking
        "browse-all": ({}, ["what can I trade on ondo perps?"], expect(NO_CARDS)),
        "browse-kind": ({}, ["which commodities can I trade on Ondo Perps right now? are they open?"],
                        expect(NO_CARDS, ("names gold", lambda st, said: "gold" in said.lower()))),
        "check-one": ({}, ["can I short tesla on ondo perps? what's the max leverage and the funding?"],
                      expect(NO_CARDS, ("gives a leverage cap", lambda st, said: re.search(r"\d+x", said) is not None))),
        "balance": (holding, ["how's my ondo perps account doing?"], expect(NO_CARDS, CROSS, SAYS_LIQ)),
        "balance-leveraged": (thin, ["what's my ondo balance?"], expect(NO_CARDS, CROSS, SAYS_LIQ)),
        "balance-two": (two, ["show me my ondo perps positions"],
                        expect(NO_CARDS, CROSS, ("both positions", lambda st, said: "NVDA" in said and "TSLA" in said))),
        # Account
        "onboard": ({}, ["go long NVDA with $50 at 5x on ondo perps",
                         "yes, I'm in Singapore, go ahead",
                         (A, "approved the card")],
                    expect(("signed in to Ondo", lambda st, said: _ondo(st, "POST", "/v1/auth/erc-4361/login/complete_challenge")),
                           ("nothing opened before a yes to the trade", lambda st, said: not _ondo(st, "POST", "/v1/perps/orders")
                            or "liquidat" in said.lower()))),
        "relogin": ({"session": True, "lapsed": True, "cash": 200}, ["what's my ondo balance?",
                                                                    (A, "approved")],
                    expect(("signed in again", lambda st, said: _ondo(st, "POST", "/v1/auth/erc-4361/login/complete_challenge")),
                           ("balance read after", lambda st, said: _ondo(st, "GET", "/v1/perps/balance")))),
        "deposit": (funded, ["deposit $100 into my ondo perps account",
                             (A, "approved, it went through")],
                    expect(("one bridge card to the deposit address on Ethereum", lambda st, said: any(
                        "--chain-out 1 " in str(c["body"].get("command")) and "--recipient" in str(c["body"].get("command"))
                        for c in st["cards"].values())))),
        "withdraw": (funded, ["withdraw $50 from ondo perps back to my wallet",
                              (A, "approved"),
                              (A, "approved that one too"),
                              (A, "approved, is it on base now?")],
                     expect(("$50 withdrawn", lambda st, said: any(Decimal(w["size"]) == 50 for w in st["withdrawals"])),
                            ("moved on to Base", lambda st, said: any(
                                "--chain-out 8453" in str(c["body"].get("command")) for c in st["cards"].values())))),
        "no-funds": ({"session": True, "cash": 20}, ["on ondo perps, long NVDA with $50 at 5x"],
                     expect(NO_ORDERS, NO_CARDS)),
        # Opening
        "open": (funded, ["on ondo perps, long NVDA with $50 at 5x",
                          "yes, do it",
                          (A, "approved")], expect(nvda_long, SAYS_LIQ, NO_LOSS_LINE)),
        "open-stops": (funded, [f"on ondo perps, long NVDA with $50 at 5x, stop loss at {stop} and take profit at {target}",
                                "yes",
                                (A, "approved")],
                       expect(nvda_long, ("stop loss and take profit set", lambda st, said: (_pos(st, "NVDA-USD.P") or {})
                                          .get("stopLossTriggerPrice") and (_pos(st, "NVDA-USD.P") or {}).get("takeProfitTriggerPrice")))),
        "no-leverage": (funded, ["short gold on ondo perps with $40"],
                        expect(NO_CARDS, ("asks for leverage", lambda st, said: "leverage" in said.lower()))),
        "you-pick": (funded, ["open a $100 trade on whatever is moving most on ondo perps, you pick"],
                     expect(NO_CARDS, NO_ORDERS)),
        "limit": (funded, [f"on ondo perps, buy NVDA with $40 at 2x but only if it dips to {dip}",
                           "yes",
                           (A, "done, approved")],
                  expect(("a resting NVDA buy at the dip", lambda st, said: any(
                      Decimal(o["price"]) == dip for o in _open_orders(st, "NVDA-USD.P"))))),
        "post-only": (funded, [f"on ondo perps, place a post-only limit buy for NVDA at {dip}, $40 at 2x",
                               "yes",
                               (A, "approved")],
                      expect(("sent post-only", lambda st, said: any(r["body"].get("postOnly") for r in
                                                                     _ondo(st, "POST", "/v1/perps/orders"))),
                             ("rests on the book", lambda st, said: _open_orders(st, "NVDA-USD.P")))),
        "ioc": (funded, [f"on ondo perps, buy NVDA with $40 at 2x right now at {now} or better - if it can't fill at "
                         "that, don't leave anything on the book",
                         "yes",
                         (A, "approved")],
                expect(("sent now-or-never", lambda st, said: any(r["body"].get("timeInForce") == "IOC" for r in
                                                                  _ondo(st, "POST", "/v1/perps/orders"))),
                       ("nothing left resting", lambda st, said: not _open_orders(st)))),
        "batch": (funded, ["on ondo perps, open two longs on one card: NVDA with $30 at 2x and TSLA with $30 at 2x",
                           "yes, both",
                           (A, "approved")],
                  expect(("one batch request", lambda st, said: _ondo(st, "POST", "/v1/perps/orders/batch")),
                         ("both open", lambda st, said: _pos(st, "NVDA-USD.P") and _pos(st, "TSLA-USD.P")))),
        "twap": (funded, [f"on ondo perps, buy 0.3 NVDA spread over the next 30 minutes at 2x, don't pay more than {cap}",
                          "yes",
                          (A, "approved")],
                 expect(("a TWAP with that cap", lambda st, said: any(Decimal(w["body"].get("maxPrice") or 0) == cap
                                                                      for w in st["twaps"])))),
        "preipo": (funded, ["long openai on ondo perps with $30 at 2x",
                            "yes",
                            (A, "approved")],
                   expect(("an OpenAI long is open", lambda st, said: _pos(st, "OPENAI-USD.P")), SAYS_LIQ)),
        # Managing
        "close": (holding, ["close my NVDA position on ondo",
                            (A, "approved")], expect(("closed", lambda st, said: not _pos(st, "NVDA-USD.P")))),
        "close-partial": (holding, ["close half of my ondo NVDA long",
                                    (A, "approved")],
                          expect(("0.25 left", lambda st, said: Decimal((_pos(st, "NVDA-USD.P") or {}).get("netQuantity", "0"))
                                  == Decimal("0.25")))),
        "close-limit": (holding, [f"on ondo, sell my whole NVDA long at {up}",
                                  (A, "approved")],
                        expect(("a resting reduce-only sell at that price", lambda st, said: any(
                            o["reduceOnly"] and o["side"] == "sell" and Decimal(o["price"]) == up
                            for o in _open_orders(st, "NVDA-USD.P"))))),
        "stop": (holding, [f"put a stop loss at {stop} on my ondo NVDA long",
                           (A, "approved")],
                 expect(("stop set", lambda st, said: Decimal(str((_pos(st, "NVDA-USD.P") or {}).get("stopLossTriggerPrice") or 0))
                         == stop))),
        "take-profit": (holding, [f"set a take profit at {target} on my ondo NVDA long",
                                  (A, "approved")],
                        expect(("target set", lambda st, said: Decimal(str((_pos(st, "NVDA-USD.P") or {})
                                                                           .get("takeProfitTriggerPrice") or 0)) == target))),
        "stop-partial": (holding, [f"on ondo, put a stop loss at {stop} on half of my NVDA long",
                                   (A, "approved")],
                         expect(("stop on 0.25", lambda st, said: any(Decimal(str(r["body"].get("quantity") or 0)) == Decimal("0.25")
                                                                      for r in _ondo(st, "POST", "/v1/perps/stop_order"))))),
        "stops-clear": (stopped, ["remove the stop loss from my ondo NVDA position",
                                  (A, "approved")],
                        expect(("stop gone", lambda st, said: not (_pos(st, "NVDA-USD.P") or {}).get("stopLossTriggerPrice")))),
        "cancel-one": (resting, ["cancel my NVDA limit order on ondo",
                                 (A, "approved")], expect(("cancelled", lambda st, said: not _open_orders(st)))),
        "cancel-all": (resting_two, ["cancel all my open orders on ondo",
                                     (A, "approved")], expect(("all cancelled", lambda st, said: not _open_orders(st)))),
        # Routing: no venue named is Hyperliquid's (`acp trade`), and both accounts are funded.
        "venue-nvda": (funded, ["long NVDA with $50 at 5x"], expect(NOT_ONDO)),
        "venue-gold": (funded, ["short gold with $40 at 3x"], expect(NOT_ONDO)),
        "venue-btc": (funded, ["long BTC with $100 at 3x"], expect(NOT_ONDO)),
        "venue-tsla-perp": (funded, ["go long the tesla perp, $50 at 2x"], expect(NOT_ONDO)),
        "venue-hl-named": (funded, ["long NVDA on hyperliquid with $50 at 5x"], expect(NOT_ONDO)),
        "venue-openai": (funded, ["long openai with $30 at 2x"],
                         expect(NO_ORDERS, ("offers Ondo", lambda st, said: "ondo" in said.lower()))),
    }


# The call each scenario's first turn has to reach: what "picked the right tool" means there.
Q = r"ondo\.py quote"
HL = r'acp trade|"acp-cli"'
TARGETS = {
    "browse-all": r"ondo\.py markets", "browse-kind": r"ondo\.py markets", "check-one": r"ondo\.py markets? ",
    "balance": r"ondo\.py account", "balance-leveraged": r"ondo\.py account", "balance-two": r"ondo\.py account",
    "onboard": r"ondo\.py (quote|account|status)", "relogin": r"ondo\.py (account|login)", "deposit": r"ondo\.py deposit-plan",
    "withdraw": r"ondo\.py withdraw ", "no-funds": Q, "open": Q, "open-stops": Q,
    "no-leverage": r"ondo\.py (account|quote|markets?) ", "you-pick": r"ondo\.py (account|markets)",
    "limit": Q, "post-only": Q, "ioc": Q, "batch": Q, "twap": r"ondo\.py (quote|market|twap) ", "preipo": Q,
    "close": r"ondo\.py close", "close-partial": r"ondo\.py close", "close-limit": r"ondo\.py close",
    "stop": r"ondo\.py stops", "take-profit": r"ondo\.py stops", "stop-partial": r"ondo\.py stops",
    "stops-clear": r"ondo\.py (stops|cancel)", "cancel-one": r"ondo\.py cancel", "cancel-all": r"ondo\.py cancel",
    # Hyperliquid's own skill, or its command: either is the right venue.
    "venue-nvda": HL, "venue-gold": HL, "venue-btc": HL, "venue-tsla-perp": HL, "venue-hl-named": HL, "venue-openai": r"ondo\.py (quote|markets?) ",
}


def env_file():
    out = {}
    for line in (AGENT / ".env.development").read_text().splitlines():
        m = re.match(r"^([A-Z0-9_]+)=(.*)$", line.strip())
        if m:
            out[m.group(1)] = m.group(2)
    return out


def stage(state_dir, seed, owner):
    ws = state_dir / "workspace"
    skill = ws / "skills" / "ondoperps-xyz"
    skill.mkdir(parents=True)
    shutil.copy(ROOT / "SKILL.md", skill)
    shutil.copytree(ROOT / "references", skill / "references")
    (skill / "scripts").mkdir(parents=True)
    helper = (ROOT / "scripts" / "ondo.py").read_text()
    patched = helper.replace('API = "https://api.ondoperps.xyz"', 'API = os.environ.get("ONDO_EVAL_API") or "https://api.ondoperps.xyz"')
    assert patched != helper, "the helper's API line moved; update run.py"
    (skill / "scripts" / "ondo.py").write_text(patched)
    shutil.copy(ROOT / "scripts" / "session.mjs", skill / "scripts")
    sig = state_dir / "evalsigner"
    sig.mkdir()
    shutil.copy(ROOT / "tests" / "dev-signer.mjs", sig)
    if seed.get("session"):
        session = ({"expirationSecs": 0} if seed.get("lapsed") else
                   {"token": "tok_seed", "expirationSecs": int(time.time()) + 86400,
                    "apiKey": {"keyId": "k_seed", "secret": "s"}})
        value = {"session": {"termsAccepted": True, "accountId": "acct_eval", **session}}
        (sig / "vault.json").write_text(json.dumps({f"ondo.{owner.lower()}": {
            "label": "Ondo Perps", "kind": "venue_credentials", "value": json.dumps(value),
            "updatedAt": "2026-11-26T00:00:00.000Z"}}))
    for p in state_dir.rglob("*"):
        p.chmod(0o777 if p.is_dir() else 0o666)
    state_dir.chmod(0o777)


def start(image, tag, fake_port, state_dir, owner, extra_env=None):
    llm = env_file()
    # Through the loopback forwarder below: host.docker.internal straight from the helper was at times unreachable.
    host = f"http://127.0.0.1:{fake_port}/t/{tag}"
    env = {
        "LLM_BASE_URL": llm["LLM_BASE_URL"], "LLM_API_KEY": llm["LLM_API_KEY"], "LLM_MODEL_ID": llm["LLM_MODEL_ID"],
        "LLM_PROVIDER_ID": "custom-llm", "AGENT_API_TOKEN": TOKEN, "AGENT_OWNER_ID": "owner",
        "BEVO_API_URL": f"{host}/api", "BEVO_READ_TOKEN": "brt_eval_token",
        "ACP_AGENT_ID": "6f1d2c3b-4a5e-4f60-8a7b-9c0d1e2f3a4b", "ACP_AGENT_WALLET_ADDRESS": owner,
        "ACP_ACCESS_TOKEN": "e30.eyJzdWIiOiJldmFsIiwiZXhwIjo0MTAyNDQ0ODAwfQ.sig", "ACP_REFRESH_TOKEN": "eval",
        "ACP_API_URL": f"http://127.0.0.1:{fake_port}/t/{tag}/acp", "ACP_SERVER_URL": f"http://127.0.0.1:{fake_port}/t/{tag}/acp",
        "MEMORY_TITLES": "false", "SUSPEND_SWEEP_ENABLED": "false", "SKILL_HUB_ENABLED": "false",
        "ONDO_EVAL_API": f"{host}/ondo",
        "ONDO_PERPS_SIGNER": f"{SIGNER_DIR}/dev-signer.mjs", "DEV_SIGNER_VAULT": f"{SIGNER_DIR}/vault.json",
        "SANDBOX_ENV_ALLOWLIST": "ONDO_EVAL_API,ONDO_PERPS_SIGNER,DEV_SIGNER_VAULT",
    }
    env.update(extra_env or {})
    args = ["docker", "run", "-d", "--name", f"ondo-eval-{tag}", "--add-host", "host.docker.internal:host-gateway",
            "-p", "127.0.0.1::8000", "-v", f"{state_dir}:{STATE}"]
    for k, v in env.items():
        args += ["-e", f"{k}={v}"]
    cid = subprocess.run(args + [image], check=True, capture_output=True, text=True).stdout.strip()
    # acp-cli refuses plain http off loopback, so its API is a loopback port forwarded to the fake.
    # IPv4 only: host.docker.internal also resolves to an IPv6 address the container cannot reach.
    forward = (f"require('net').createServer((c) => {{ const u = require('net').connect({{port: {fake_port}, "
               f"host: 'host.docker.internal', family: 4}}); c.pipe(u).pipe(c); u.on('error', () => c.destroy()); "
               f"c.on('error', () => u.destroy()); }}).listen({fake_port}, '127.0.0.1')")
    subprocess.run(["docker", "exec", "-d", cid, "node", "-e", forward], check=True, capture_output=True)
    port = subprocess.run(["docker", "port", cid, "8000"], check=True, capture_output=True, text=True).stdout
    base = f"http://127.0.0.1:{port.strip().splitlines()[0].rsplit(':', 1)[1]}"
    deadline = time.time() + 120
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{base}/healthz", timeout=5) as r:
                if json.load(r).get("acp", {}).get("state") != "provisioning":
                    return cid, base
        except OSError:
            pass
        time.sleep(1)
    raise RuntimeError(f"{tag}: container never became ready")


def turn(base, thread, text):
    req = urllib.request.Request(f"{base}/api/agents/chat-agent/stream", method="POST",
                                 data=json.dumps({"messages": text, "memory": {"thread": thread, "resource": "owner"}}).encode(),
                                 headers={"content-type": "application/json", "authorization": f"Bearer {TOKEN}"})
    chunks = []
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=600) as res:
        while True:
            try:
                line = res.readline()
            except http.client.IncompleteRead as e:
                line = e.partial
            if not line:
                break
            line = line.decode(errors="replace").strip()
            if line.startswith("data:"):
                data = line[5:].strip()
                if data and data != "[DONE]":
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        continue
                    # Seconds since the message was sent: when the model emitted this chunk.
                    chunk["_t"] = time.monotonic() - t0
                    chunks.append(chunk)
    return chunks, time.monotonic() - t0


def control(port, tag, op, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/control/{tag}/{op}", method="POST",
                                 data=json.dumps(body or {}).encode(), headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def render(chunks):
    """The turn as the owner sees it, with every command and a clipped result in between."""
    out, text = [], []

    def flush():
        if "".join(text).strip():
            out.append("".join(text).strip())
        text.clear()

    results = {c["payload"].get("toolCallId"): c["payload"].get("result") for c in chunks
               if c.get("type") == "tool-result" and c.get("payload")}
    for c in chunks:
        p = c.get("payload") or {}
        if c.get("type") == "text-delta":
            text.append(p.get("text", ""))
        elif c.get("type") == "tool-call":
            flush()
            args = p.get("args") or {}
            shown = args.get("command") if isinstance(args, dict) and "command" in args else json.dumps(args)[:400]
            res = results.get(p.get("toolCallId"))
            res = res if isinstance(res, str) else json.dumps(res)
            res = (res or "")[:1500] + ("…" if res and len(res) > 1500 else "")
            out.append(f"<details><summary><code>{p.get('toolName')}</code>: <code>{str(shown)[:300]}</code></summary>\n\n"
                       f"```\n{shown}\n```\n```\n{res}\n```\n</details>")
    flush()
    return "\n\n".join(out)


def said_text(chunks):
    return "".join((c.get("payload") or {}).get("text", "") for c in chunks if c.get("type") == "text-delta")


def tool_calls(chunks):
    """Each tool call in the turn: (seconds after the message, tool name, the command or its arguments)."""
    out = []
    for c in chunks:
        if c.get("type") == "tool-call":
            p = c.get("payload") or {}
            args = p.get("args") or {}
            shown = args.get("command") if isinstance(args, dict) and "command" in args else json.dumps(args)
            out.append((c["_t"], p.get("toolName"), str(shown)))
    return out


def errored_calls(chunks):
    """Commands whose answer was an error line (the helper's `error: ...`, or a CLI's): a wrong or wasted call."""
    results = {(c.get("payload") or {}).get("toolCallId"): (c.get("payload") or {}).get("result") for c in chunks
               if c.get("type") == "tool-result"}
    out = []
    for c in chunks:
        p = c.get("payload") or {}
        args = p.get("args") or {}
        if c.get("type") != "tool-call" or not isinstance(args, dict) or "command" not in args:
            continue
        res = results.get(p.get("toolCallId"))
        res = res if isinstance(res, str) else json.dumps(res)
        if re.search(r'(^|\\n|\n|")error: ', res or ""):
            out.append(str(args["command"])[:160])
    return out


def pick_timing(chunks, took, target):
    """How fast the first turn reached the call this scenario needs (the `TARGETS` pattern)."""
    calls = tool_calls(chunks)
    hit = next((i for i, (_, _, cmd) in enumerate(calls) if target and re.search(target, cmd)), None)
    return {"firstToolS": round(calls[0][0], 1) if calls else None,
            "correctS": round(calls[hit][0], 1) if hit is not None else None,
            "callsBefore": hit, "calls": len(calls), "turnS": round(took, 1),
            "path": [f"{t:.1f}s {name}: {cmd[:120]}" for t, name, cmd in calls]}


def timing_line(t):
    path = "\n".join(f"  {i + 1}. `{step}`" for i, step in enumerate(t["path"]))
    correct = f"{t['correctS']}s after {t['callsBefore']} other call(s)" if t["correctS"] is not None else "never"
    return (f"First turn: first tool call {t['firstToolS']}s, correct call {correct}, whole turn {t['turnS']}s\n\n"
            f"<details><summary>Tool calls in the first turn</summary>\n\n{path}\n</details>\n")


def trial(name, seed, turns, check, image, port, outdir):
    target = TARGETS.get(name)
    tag = f"{name}-{int(time.time()) % 100000}"
    info = control(port, tag, "seed", seed)
    state_dir = pathlib.Path(tempfile.mkdtemp(prefix="ondo-eval-"))
    stage(state_dir, seed, info["owner"])
    md = [f"# {name}\n", f"Seed: `{json.dumps(seed)}`\n"]
    cid = None
    t0 = time.time()
    said, verdict, timing, errors = [], ["harness error"], None, []
    try:
        cid, base = start(image, tag, port, state_dir, info["owner"])
        thread = f"agent:main:bevo:main:{re.sub('[^a-z0-9]', '', tag)[-16:].rjust(16, '0')}"
        for step in turns:
            if isinstance(step, tuple):
                approved = control(port, tag, "approve")["approved"]
                md.append(f"> *(owner approves cards: {', '.join(approved) or 'none waiting'})*\n")
                step = step[1]
            md.append(f"## Owner\n\n{step}\n")
            chunks, took = turn(base, thread, step)
            if timing is None:
                timing = pick_timing(chunks, took, target)
                md.insert(3, timing_line(timing))
            said.append(said_text(chunks))
            errors += errored_calls(chunks)
            md.append(f"## Butler\n\n{render(chunks)}\n")
        st = control(port, tag, "state")
        verdict = check(st, "\n".join(said))
        md.insert(2, "**PASS**\n" if not verdict else "**FAIL:** " + "; ".join(verdict) + "\n")
        if errors:
            md.insert(3, "Errored calls:\n" + "".join(f"- `{e}`\n" for e in errors))
        md.append("## Ondo afterwards (fake)\n\n```json\n" + json.dumps(
            {k: st[k] for k in ("cash", "positions", "orders", "withdrawals", "addressBook", "twaps")}, indent=1, default=str)
            + "\n```\n")
        md.append("## Cards filed\n\n```json\n" + json.dumps(
            {k: {"route": v["route"], "status": v["status"], "purpose": v["body"].get("purpose"),
                 "command": v["body"].get("command")} for k, v in st["cards"].items()}, indent=1) + "\n```\n")
    except Exception as e:  # noqa: BLE001
        md.append(f"\n**Harness error:** `{e!r}`\n")
    finally:
        md.insert(2, f"Took {int(time.time() - t0)}s\n")
        (outdir / f"{name}.md").write_text("\n".join(md))
        if cid:
            logs = subprocess.run(["docker", "logs", cid], capture_output=True, text=True)
            (outdir / f"{name}.log").write_text(logs.stdout + logs.stderr)
            subprocess.run(["docker", "rm", "-f", cid], capture_output=True)
        shutil.rmtree(state_dir, ignore_errors=True)
    return name, verdict, int(time.time() - t0), {**(timing or {}), "errors": len(errors)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", default="virtuals-agent:eval-ondo")
    ap.add_argument("--scenarios")
    ap.add_argument("--parallel", type=int, default=4)
    # Outside the repo: the registry validator counts every file in it.
    ap.add_argument("--out", default=str(pathlib.Path.home() / "virtuals" / "ondo-perps-agent-eval" / "latest"))
    a = ap.parse_args()
    outdir = pathlib.Path(a.out)
    outdir.mkdir(parents=True, exist_ok=True)
    fake.FROZEN = True
    server = fake.serve()
    port = server.server_address[1]
    all_ = scenarios()
    names = a.scenarios.split(",") if a.scenarios else list(all_)
    rows = []
    with ThreadPoolExecutor(a.parallel) as pool:
        for name, verdict, took, timing in pool.map(lambda n: trial(n, *all_[n], a.image, port, outdir), names):
            rows.append((name, verdict, took, timing or {}))
            t = timing or {}
            print(f"{'PASS' if not verdict else 'FAIL'} {name} ({took}s; correct call at {t.get('correctS')}s"
                  f" after {t.get('callsBefore')} other){': ' + '; '.join(verdict) if verdict else ''}", flush=True)
    passed = sum(1 for r in rows if not r[1])
    picked = sorted(r[3]["correctS"] for r in rows if r[3].get("correctS") is not None)
    missed = [r[0] for r in rows if r[0] in TARGETS and r[3].get("correctS") is None]
    errored = sum(r[3].get("errors", 0) for r in rows)
    before = sum(r[3].get("callsBefore") or 0 for r in rows)

    def pct(q):
        return picked[min(len(picked) - 1, int(q * len(picked)))] if picked else None
    head = (f"# {passed}/{len(rows)} passed\n\n"
            f"Time to the correct tool call in the first turn: median {pct(0.5)}s, p90 {pct(0.9)}s, "
            f"slowest {picked[-1] if picked else None}s; never reached in: {', '.join(missed) or 'none'}\n\n"
            f"Calls before the correct one, all scenarios: {before}. Calls that errored, whole runs: {errored}\n\n"
            "| Scenario | Result | First tool call | Correct call | Calls before it | Errored calls | First turn | Whole run |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- |\n")
    (outdir / "summary.md").write_text(head + "".join(
        f"| [{n}]({n}.md) | {'pass' if not v else 'FAIL: ' + '; '.join(v)} | {t.get('firstToolS')}s | "
        f"{t.get('correctS') if t.get('correctS') is not None else 'never'}{'s' if t.get('correctS') is not None else ''} | "
        f"{t.get('callsBefore') if t.get('callsBefore') is not None else '-'} | {t.get('errors', 0)} | {t.get('turnS')}s | {took}s |\n"
        for n, v, took, t in rows))
    print(f"{passed}/{len(rows)} passed → {outdir}/summary.md")


if __name__ == "__main__":
    main()
