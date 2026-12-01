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


def ask(kind):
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
    return {"loopFound": bool(loop), "loginAbove": "login" in run_first,
            "depositAbove": "deposit-plan" in run_first or "deposit_plan" in run_first}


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
    cid, md, row = None, [f"# Trial {i}\n"], {"trial": i}
    try:
        boot = time.time()
        cid, base = harness.start(image, tag, port, state_dir, info["owner"], extra)
        row["bootS"] = round(time.time() - boot, 1)
        thread = f"agent:main:bevo:main:{re.sub('[^a-z0-9]', '', tag)[-16:].rjust(16, '0')}"
        t0, turns, calls = time.time(), [], []
        text = ask(kind)
        for n in range(MAX_TURNS):
            sent = time.time()
            md.append(f"## Owner\n\n{text}\n")
            chunks, took = harness.turn(base, thread, text)
            turns.append(round(took, 1))
            calls += [(round(sent - t0 + t, 1), name, cmd) for t, name, cmd in harness.tool_calls(chunks)]
            md.append(f"## Butler ({took:.1f}s)\n\n{harness.render(chunks)}\n")
            st = harness.control(port, tag, "state")
            if filed(st):
                break
            text = FOLLOW_UP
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
        if made:
            body = made[0]["body"]
            code = str(body.get("code") or "")
            row["template"] = (body.get("env") or {}).get("RECIPE") or body.get("recipe")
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


def summary(rows, image, label=""):
    done = sorted(r["filedS"] for r in rows if r.get("filedS") is not None)

    def stat(values):
        if not values:
            return "n/a"
        return (f"median {statistics.median(values):.0f}s, min {min(values):.0f}s, max {max(values):.0f}s"
                f" (n={len(values)})")
    lines = [f"# Ondo duty creation benchmark{(': ' + label) if label else ''}\n", f"Image `{image}`; duty coder off (as staging); model from "
             "virtuals-agent `.env.development`.\n",
             f"Filed {len(done)}/{len(rows)}. Ask → duty filed: {stat(done)}.\n",
             f"First turn alone: {stat([r['turnS'][0] for r in rows if r.get('turnS')])}.\n",
             "| Trial | Filed | Ask → filed | Turns (s each) | Tool calls | duty_create calls | Dry runs | Code lines | "
             "Own wallet / fund / autoExecute | Sign-in / deposit above the loop | Template | Container boot |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in rows:
        d = r.get("duty") or {}
        lines.append(f"| {r['trial']} | {'yes' if r.get('filed') else 'no'} | {r.get('filedS')}s | "
                     f"{r.get('turns')} ({', '.join(map(str, r.get('turnS') or []))}) | {r.get('toolCalls')} | "
                     f"{r.get('dutyCreateCalls')} | {r.get('dryRuns')} | {d.get('codeLines')} | "
                     f"{d.get('wallet')} / {d.get('fundUsdc')} / {d.get('autoExecute')} | "
                     f"{d.get('loginAbove')} / {d.get('depositAbove')} | {r.get('template') or '-'} | {r.get('bootS')}s |"
                     + (f" error: {r['error'][:80]}" if r.get("error") else ""))
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--n", type=int, default=5)
    ap.add_argument("--parallel", type=int, default=2)
    ap.add_argument("--ask", choices=("dip", "simple"), default="dip")
    ap.add_argument("--registry", help="a recipe registry folder (index.json + <name>/<version>/) to serve as file://")
    ap.add_argument("--label", default="")
    ap.add_argument("--out", default=str(pathlib.Path.home() / "virtuals" / "ondo-perps-agent-eval" / "duty-bench"))
    a = ap.parse_args()
    outdir = pathlib.Path(a.out) / time.strftime("%Y%m%d-%H%M%S")
    outdir.mkdir(parents=True, exist_ok=True)
    fake.FROZEN = True
    port = fake.serve().server_address[1]
    with ThreadPoolExecutor(a.parallel) as pool:
        rows = list(pool.map(lambda i: trial(i, a.image, port, outdir, a.ask, a.registry), range(1, a.n + 1)))
    for r in rows:
        print(json.dumps({k: v for k, v in r.items() if k != "duty"}), flush=True)
    text = summary(rows, a.image, a.label)
    (outdir / "SUMMARY.md").write_text(text)
    print(text)
    print(f"transcripts: {outdir}")


if __name__ == "__main__":
    main()
