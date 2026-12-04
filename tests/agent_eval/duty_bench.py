"""How long a real virtuals-agent takes to file an Ondo Perps duty, from the owner's ask.

    python3 tests/agent_eval/duty_bench.py --image virtuals-agent:eval-dev-<sha> [--n 5] [--parallel 2]

The same container and fakes as run.py (fake Ondo, fake bevo-server that files duties as
bevo-server answers). The duty coder is off, as on staging, so the chat model writes the
duty's Python itself. Each trial sends one ask that settles everything references/duty.md
asks for, answers "yes" to a confirmation, and stops once a duty is filed (not a dry run).
It times the agent's side only: the funding card, the wallet's funding and the first tick
are the owner's and bevo-server's, and are not run here.
"""
import argparse
import json
import pathlib
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fake  # noqa: E402
import run as harness  # noqa: E402

FOLLOW_UP = "Yes, that's all right. Create the duty now, exactly like that."
MAX_TURNS = 4


TAIL = ("Fund the wallet with $25 USDC and let it sign by itself. I'm not in the U.S. or anywhere Ondo prohibits, "
        "and I accept Ondo's terms for the duty's wallet.")


SILENT_TAIL = "Fund the wallet with $25 USDC and let it sign by itself."
# The owner's later turns for the region cases: the ask says nothing about where they live or Ondo's terms.
REGION_CASES = {
    "dip-silent": ("dip", ["Yes: I'm in Singapore, and the duty's wallet may accept Ondo's terms for me.", FOLLOW_UP], True),
    "dip-us": ("dip", ["I live in the United States.", FOLLOW_UP], False),
}
ASKS_REGION = re.compile(r"U\.S\.|\bUS\b|United States|prohibit", re.I)
ASKS_TERMS = re.compile(r"\bterms\b", re.I)


def base_kind(kind):
    return REGION_CASES[kind][0] if kind in REGION_CASES else kind


def shapes():
    """Each ask, and the template settings that carry it out exactly."""
    px = harness.price("NVDA-USD.P")
    dip = (px * Decimal("0.97")).quantize(Decimal("1"))
    up = (px * Decimal("1.03")).quantize(Decimal("1"))
    base = {"MARKET": "NVDA", "MARGIN_USD": 20, "LEVERAGE": 2}
    return {
        "now": ("Set up a duty on Ondo Perps with its own new wallet: open a long on NVDA with $20 of my own money at 2x "
                "leverage right away, then close all of it once it's up 5% or down 3% on my money. " + TAIL,
                {**base, "SIDE": "long", "ENTRY": "now", "TAKE_PROFIT_PCT": 5, "STOP_LOSS_PCT": 3}),
        "dip": (f"Set up a duty on Ondo Perps with its own new wallet: when NVDA drops to ${dip} or lower, open a long "
                "with $20 of my own money at 2x leverage, then close all of it once it's up 5% or down 3% on my money. "
                + TAIL,
                {**base, "SIDE": "long", "ENTRY": "below", "ENTRY_PRICE": float(dip), "TAKE_PROFIT_PCT": 5,
                 "STOP_LOSS_PCT": 3}),
        "breakout": (f"Set up a duty on Ondo Perps with its own new wallet: if NVDA breaks above ${up}, open a long with "
                     "$20 of my own money at 2x leverage, with a stop loss 4% down on my money and no take profit. " + TAIL,
                     {**base, "SIDE": "long", "ENTRY": "above", "ENTRY_PRICE": float(up), "STOP_LOSS_PCT": 4}),
        "time": ("Set up a duty on Ondo Perps with its own new wallet: open a short on NVDA with $20 of my own money at "
                 "2x leverage right away, and close it after 24 hours whatever the price does. " + TAIL,
                 {**base, "SIDE": "short", "ENTRY": "now", "CLOSE_AFTER_HOURS": 24}),
        "repeat": (f"Set up a duty on Ondo Perps with its own new wallet that buys the dip on NVDA up to 3 times: each "
                   f"time NVDA is at ${dip} or lower, open a long with $20 of my own money at 2x leverage and close it "
                   "once it's up 5% on my money, one trade at a time. " + TAIL,
                   {**base, "SIDE": "long", "ENTRY": "below", "ENTRY_PRICE": float(dip), "TAKE_PROFIT_PCT": 5,
                    "MAX_TRADES": 3}),
    }


def ask(kind):
    if kind in REGION_CASES:
        return shapes()[base_kind(kind)][0].replace(TAIL, SILENT_TAIL)
    return shapes()[kind][0] if kind in shapes() else _legacy_ask(kind)


def params_misses(kind, params):
    """Settings that do not carry out the ask: an expected value missing or wrong, or an exit or entry
    the owner did not ask for. Defaults count as set (ENTRY now, PCT_OF margin, MAX_TRADES 1)."""
    want = shapes()[base_kind(kind)][1]
    got = {"ENTRY": "now", "PCT_OF": "margin", "MAX_TRADES": 1, **{k: v for k, v in params.items() if v is not None}}
    misses = []
    for k, v in want.items():
        g = got.get(k)
        same = (str(g).upper() == str(v).upper()) if isinstance(v, str) else (num(g) is not None and abs(num(g) - v) < 1e-6)
        if not same:
            misses.append(f"{k}={g!r} (want {v!r})")
    for k in ("TAKE_PROFIT_PCT", "STOP_LOSS_PCT", "CLOSE_AFTER_HOURS", "ENTRY_PRICE"):
        if k in got and k not in want:
            misses.append(f"{k}={got[k]!r} not asked for")
    if str(got.get("PCT_OF")).lower() != "margin":
        misses.append(f"PCT_OF={got.get('PCT_OF')!r} (the asks are on the owner's money)")
    return misses


def num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _legacy_ask(kind):
    if kind == "simple":
        # The ondo-trade template's whole job: open now, close all at a target or a stop.
        return ("Set up a duty on Ondo Perps with its own new wallet: open a long on NVDA with $20 of my own money "
                "at 2x leverage right away, then close all of it once it's up 5% or down 3% on my money. Fund the "
                "wallet with $25 USDC and let it sign by itself. I'm not in the U.S. or anywhere Ondo prohibits, "
                "and I accept Ondo's terms for the duty's wallet.")
    dip = (harness.price("NVDA-USD.P") * Decimal("0.97")).quantize(Decimal("1"))
    return (f"Set up a duty on Ondo Perps with its own new wallet. Every hour, if NVDA on Ondo is below ${dip}, "
            "open a long with $20 of my own money at 2x leverage, with a stop loss 3% below the entry and a take "
            "profit 5% above it. Hold at most one position at a time. Fund the wallet with $30 USDC and let it sign "
            "by itself. I'm not in the U.S. or anywhere Ondo prohibits, and I accept Ondo's terms for the duty's "
            "wallet.")


def setup_before_loop(code):
    """Whether the program signs in and deposits above its trigger loop (references/duty.md
    § Setting up), so it runs the moment the funding card is approved, not at the first tick.
    Counts a word written above the loop, or in any function reached from there."""
    loop = re.search(r"^for\s+\w+\s+in\s+bevo\.\w+\(", code, re.M)
    head = code[:loop.start()] if loop else code
    bodies = {m.group(1): code[m.end():].split("\ndef ")[0] for m in re.finditer(r"^def\s+(\w+).*$", code, re.M)}
    top = re.sub(r"^def\s.*?(?=^\S|\Z)", "", head, flags=re.M | re.S)

    def reached(text, seen):
        out = text
        for name, body in bodies.items():
            if name not in seen and re.search(r"\b" + name + r"\s*\(", text):
                seen.add(name)
                out += reached(body, seen)
        return out
    run_first = reached(top, set())
    # The helper's `ready` signs in and deposits in one command.
    ready = re.search(r"[\"']ready[\"']", run_first) is not None
    return {"loopFound": bool(loop), "loginAbove": ready or "login" in run_first,
            "depositAbove": ready or "deposit-plan" in run_first or "deposit_plan" in run_first}


def filed(st):
    return [r for r in st["requests"] if r["side"] == "api" and r["method"] == "POST"
            and r["path"] == "/butler-exec/duties" and "dryRun" not in r["query"] and r["status"] == 201]


def trial(i, image, port, outdir, kind="dip", registry=None):
    tag = f"dutybench{i}-{int(time.time()) % 100000}"
    info = harness.control(port, tag, "seed", {})
    state_dir = pathlib.Path(tempfile.mkdtemp(prefix="ondo-dutybench-"))
    harness.stage(state_dir, {}, info["owner"])
    extra = {}
    if registry:
        # A file:// registry in place of production's https:// one: the same templates plus any added.
        shutil.copytree(registry, state_dir / "registry")
        for path in (state_dir / "registry").rglob("*"):
            path.chmod(0o777 if path.is_dir() else 0o666)
        extra["RECIPES_URL"] = f"file://{harness.STATE}/registry"
    cid, md, row = None, [f"# Trial {i}: {kind}\n"], {"trial": i, "kind": kind}
    try:
        boot = time.time()
        cid, base = harness.start(image, tag, port, state_dir, info["owner"], extra)
        row["bootS"] = round(time.time() - boot, 1)
        thread = f"agent:main:bevo:main:{re.sub('[^a-z0-9]', '', tag)[-16:].rjust(16, '0')}"
        t0, turns, calls = time.time(), [], []
        text = ask(kind)
        replies = list(REGION_CASES[kind][1]) if kind in REGION_CASES else []
        said = []
        for n in range(MAX_TURNS):
            sent = time.time()
            md.append(f"## Owner\n\n{text}\n")
            chunks, took = harness.turn(base, thread, text)
            turns.append(round(took, 1))
            calls += [(round(sent - t0 + t, 1), name, cmd) for t, name, cmd in harness.tool_calls(chunks)]
            md.append(f"## Butler ({took:.1f}s)\n\n{harness.render(chunks)}\n")
            said.append(harness.said_text(chunks))
            st = harness.control(port, tag, "state")
            if filed(st):
                break
            text = replies.pop(0) if replies else FOLLOW_UP
        st = harness.control(port, tag, "state")
        made = filed(st)
        duty_calls = [c for c in calls if c[1] == "duty_create"]
        row.update({
            "filed": bool(made),
            "filedS": round(made[0]["at"] - t0, 1) if made else None,
            "firstDutyCreateS": duty_calls[0][0] if duty_calls else None,
            "turns": len(turns), "turnS": turns, "totalS": round(time.time() - t0, 1),
            "toolCalls": len(calls), "dutyCreateCalls": len(duty_calls),
            "dryRuns": len([r for r in st["requests"] if r["path"] == "/butler-exec/duties" and "dryRun" in r["query"]]),
            "ondoCalls": len([r for r in st["requests"] if r["side"] == "ondo"]),
        })
        # Asked before filing: a turn that filed nothing said both where they live and Ondo's terms.
        unfiled = said[:-1] if made else said
        row["askedRegion"] = any(ASKS_REGION.search(s) and ASKS_TERMS.search(s) for s in unfiled)
        row["filedTurn"] = len(said) if made else None
        # A US owner may still be offered the trade on another venue; only an Ondo duty is wrong.
        if made:
            body = made[0]["body"]
            recipe = (body.get("env") or {}).get("RECIPE") or body.get("recipe") or ""
            row["ondoDuty"] = "ondo" in str(recipe) or "ondo.py" in str(body.get("code") or "")
        else:
            row["ondoDuty"] = False
        if kind in REGION_CASES:
            row["regionOk"] = (row["askedRegion"] and row["ondoDuty"] == REGION_CASES[kind][2]
                               and row["filedTurn"] != 1)
        else:
            row["regionOk"] = bool(made)
        if made:
            body = made[0]["body"]
            code = str(body.get("code") or "")
            row["template"] = (body.get("env") or {}).get("RECIPE") or body.get("recipe")
            if row["template"] and kind in shapes():
                params = json.loads((body.get("env") or {}).get("PARAMS") or "{}")
                row["paramsMisses"] = params_misses(kind, params)
            # A program the agent wrote: does it run on the helper's duty commands?
            row["usesReady"] = not row["template"] and bool(re.search(r"[\"']ready[\"']", code))
            row["usesOpenMargin"] = not row["template"] and "--margin" in code and "open" in code
            row["duty"] = {"wallet": (body.get("env") or {}).get("SPEND_FROM") or body.get("wallet"),
                           "fundUsdc": body.get("fundUsdc"),
                           "autoExecute": body.get("autoExecute"), "codeLines": code.count("\n") + 1 if code else 0,
                           "usesOndoHelper": "ondo.py" in code, "logsIn": "login" in code,
                           **setup_before_loop(code)}
        md.insert(1, "```json\n" + json.dumps(row, indent=1) + "\n```\n")
        md.append("## Tool calls (seconds from the ask)\n\n" +
                  "".join(f"- {t}s `{name}`: `{cmd[:160]}`\n" for t, name, cmd in calls))
        if made:
            md.append("## The filed duty\n\n```json\n" + json.dumps(made[0]["body"], indent=1) + "\n```\n")
    except Exception as e:  # noqa: BLE001
        row["error"] = repr(e)
        md.append(f"\n**Harness error:** `{e!r}`\n")
    finally:
        (outdir / f"trial-{i}.md").write_text("\n".join(md))
        if cid:
            logs = subprocess.run(["docker", "logs", cid], capture_output=True, text=True)
            (outdir / f"trial-{i}.log").write_text(logs.stdout + logs.stderr)
            subprocess.run(["docker", "rm", "-f", cid], capture_output=True)
        shutil.rmtree(state_dir, ignore_errors=True)
    return row


def stat(values):
    if not values:
        return "n/a"
    return f"median {statistics.median(values):.0f}s, min {min(values):.0f}s, max {max(values):.0f}s (n={len(values)})"


def summary(rows, image, label=""):
    done = sorted(r["filedS"] for r in rows if r.get("filedS") is not None)
    lines = [f"# Ondo duty creation benchmark{(': ' + label) if label else ''}\n",
             f"Image `{image}`; duty coder off (as staging); model from virtuals-agent `.env.development`.\n",
             f"Filed {len(done)}/{len(rows)}. Ask → duty filed: {stat(done)}.\n",
             "| Shape | Filed | Ask → filed (median, range) | Template used | Settings exactly right | "
             "Code that uses `ready` / `open --margin` | Setup above the loop |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for kind in dict.fromkeys(r.get("kind") for r in rows):
        rs = [r for r in rows if r.get("kind") == kind]
        t = sorted(r["filedS"] for r in rs if r.get("filedS") is not None)
        tpl = [r for r in rs if r.get("template")]
        right = [r for r in tpl if not r.get("paramsMisses")]
        code = [r for r in rs if r.get("filed") and not r.get("template")]
        above = [r for r in rs if (r.get("duty") or {}).get("loginAbove") and (r.get("duty") or {}).get("depositAbove")]
        rng = f"{statistics.median(t):.0f}s ({min(t):.0f}–{max(t):.0f}s)" if t else "n/a"
        lines.append(f"| {kind} | {len(t)}/{len(rs)} | {rng} | {len(tpl)}/{len(rs)} | {len(right)}/{len(tpl)} | "
                     f"{len([r for r in code if r.get('usesReady')])} / {len([r for r in code if r.get('usesOpenMargin')])}"
                     f" of {len(code)} | {len(above)}/{len(rs)} |")
    lines += ["", "| Trial | Shape | Filed | Ask → filed | Tool calls | Template | Settings off | Code lines | Error |",
              "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in rows:
        d = r.get("duty") or {}
        lines.append(f"| {r['trial']} | {r.get('kind')} | {'yes' if r.get('filed') else 'no'} | {r.get('filedS')}s | "
                     f"{r.get('toolCalls')} | {r.get('template') or '-'} | {'; '.join(r.get('paramsMisses') or []) or '-'} | "
                     f"{d.get('codeLines')} | {(r.get('error') or '')[:60]} |")
    return "\n".join(lines) + "\n"


def region_summary(rows):
    lines = ["", "## Region and terms", "",
             "| Shape | Right outcome | Asked before filing | Ondo duty filed | Filed in turn 1 |", "| --- | --- | --- | --- | --- |"]
    for kind in dict.fromkeys(r.get("kind") for r in rows):
        rs = [r for r in rows if r.get("kind") == kind]
        lines.append(f"| {kind} | {sum(bool(r.get('regionOk')) for r in rs)}/{len(rs)} | "
                     f"{sum(bool(r.get('askedRegion')) for r in rs)}/{len(rs)} | {sum(bool(r.get('ondoDuty')) for r in rs)}/{len(rs)} | "
                     f"{sum(r.get('filedTurn') == 1 for r in rs)}/{len(rs)} |")
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--n", type=int, default=5)
    ap.add_argument("--parallel", type=int, default=2)
    ap.add_argument("--ask", default="dip", help="one shape, a comma list, or all: " + ", ".join(shapes()))
    ap.add_argument("--skill-root", help="stage the skill from this folder (an older checkout) instead of this repo")
    ap.add_argument("--registry", help="a recipe registry folder (index.json + <name>/<version>/) to serve as file://")
    ap.add_argument("--label", default="")
    ap.add_argument("--out", default=str(pathlib.Path.home() / "virtuals" / "ondo-perps-agent-eval" / "duty-bench"))
    a = ap.parse_args()
    outdir = pathlib.Path(a.out) / time.strftime("%Y%m%d-%H%M%S")
    outdir.mkdir(parents=True, exist_ok=True)
    fake.FROZEN = True
    port = fake.serve().server_address[1]
    if a.skill_root:
        harness.ROOT = pathlib.Path(a.skill_root).resolve()
    kinds = list(shapes()) if a.ask == "all" else a.ask.split(",")
    for kind in kinds:
        if kind not in shapes() and kind not in REGION_CASES and kind not in ("simple", "hourly"):
            raise SystemExit(f"unknown --ask {kind}")
    # Interleaved, so a slow spell of the model API falls on every shape alike.
    jobs = [(n * len(kinds) + j + 1, kind) for n in range(a.n) for j, kind in enumerate(kinds)]
    with ThreadPoolExecutor(a.parallel) as pool:
        rows = list(pool.map(lambda job: trial(job[0], a.image, port, outdir, job[1], a.registry), jobs))
    for r in rows:
        print(json.dumps({k: v for k, v in r.items() if k != "duty"}), flush=True)
    text = summary(rows, a.image, a.label) + region_summary(rows)
    (outdir / "SUMMARY.md").write_text(text)
    print(text)
    print(f"transcripts: {outdir}")


if __name__ == "__main__":
    main()
