"""Hold one market delta-neutral from the duty's own wallet: a position on Ondo Perps and the same
size the other way on Hyperliquid, so the price cancels out and what is left is Ondo's rewards.

Every tick starts from what the two accounts hold now and moves them toward where they should be.
Nothing is decided from what an earlier command answered, so a lost answer, a restart or a partial
fill is put right by the next read and never by sending something again blind.

  setup   the helper's `ready` signs in and deposits into Ondo; the same amount goes to Hyperliquid
  run     Ondo opens first (the thinner book) and Hyperliquid follows whatever Ondo holds
  close   Ondo closes and Hyperliquid follows it to nothing; the cash stays at the venues

While it runs it closes both sides at the loss limit, at the end date, or once the price has moved
far enough to take half of one side's margin.

Once a side is open the program never ends itself with one still open: an order that was not
signed, a read that failed or a refusal is tried again on the next tick.

Settings: ONDO_SCRIPTS, MARKET, MARGIN_USD, LEVERAGE, ONDO_SIDE, MAX_LOSS_PCT, RUN_DAYS.
"""

import json
import math
import os
import re
import time

import bevo

PARAMS = json.loads(os.environ.get("PARAMS") or "{}")


#: What this duty tells its owner, in each language it can speak, written and reviewed with the
#: skill. A value is never translated: tickers, prices, sizes and Ondo's or a venue's own reason
#: (`why`) go in as they are.
WORDS = {
    "en": {
        "opened_long": {
            "text": "Hedge open: long {size} {MARKET} on Ondo near ${price} and the same size the other way on Hyperliquid · ${position} a side with ${margin} of your money behind each",
            "push": "Hedge open on Ondo and Hyperliquid"
        },
        "opened_short": {
            "text": "Hedge open: short {size} {MARKET} on Ondo near ${price} and the same size the other way on Hyperliquid · ${position} a side with ${margin} of your money behind each",
            "push": "Hedge open on Ondo and Hyperliquid"
        },
        "closed_time": {
            "text": "The hedge ran its {RUN_DAYS} days and both sides are closed · the two accounts hold ${value}, {result} against the start · delete this duty to bring the money home"
        },
        "closed_loss": {
            "text": "Both sides are closed at your {limit}% loss limit · the two accounts hold ${value}, {result} against the start · delete this duty to bring the money home"
        },
        "closed_moved": {
            "text": "{MARKET} moved far enough from where the hedge opened to take half of one side's margin, so both sides are closed, clear of liquidation · the two accounts hold ${value}, {result} against the start · delete this duty to bring the money home, and file a new one to carry on"
        },
        "closed_unhedged": {
            "text": "Hyperliquid would not take the hedge ({why}), so the Ondo side was closed too · the two accounts hold ${value}, {result} against the start · delete this duty to bring the money home"
        },
        "closed_gone": {
            "text": "The Ondo side was no longer open, so the Hyperliquid side was closed too · the two accounts hold ${value}, {result} against the start · delete this duty to bring the money home"
        },
        "open_failed": {
            "text": "Ondo would not take the open · {why} · nothing is open on either venue · delete this duty to bring the money home"
        },
        "ondo_unfunded": {
            "text": "The money did not reach Ondo · {why} · nothing was opened · delete this duty to bring the money home"
        },
        "hl_unfunded": {
            "text": "The money did not reach Hyperliquid · {why} · nothing was opened · delete this duty to bring the money home"
        },
        "needs_auto": {
            "text": "This duty's wallet does not sign by itself, so it cannot keep two venues in step · file it again with a wallet of its own and auto-execute"
        },
        "main_wallet": {
            "text": "This hedge runs only from a wallet of its own, never your main wallet · file it again with a new wallet"
        },
        "bad_settings": {
            "text": "This duty cannot run: {why}"
        }
    },
    "ko": {
        "opened_long": {
            "text": "헤지 진입: Ondo에서 {MARKET} {size} 롱, 가격 약 ${price}, Hyperliquid에서는 같은 크기로 반대 방향 · 한쪽당 포지션 ${position}, 각각 내 돈 ${margin} 투입",
            "push": "Ondo와 Hyperliquid에서 헤지 진입"
        },
        "opened_short": {
            "text": "헤지 진입: Ondo에서 {MARKET} {size} 숏, 가격 약 ${price}, Hyperliquid에서는 같은 크기로 반대 방향 · 한쪽당 포지션 ${position}, 각각 내 돈 ${margin} 투입",
            "push": "Ondo와 Hyperliquid에서 헤지 진입"
        },
        "closed_time": {
            "text": "헤지가 {RUN_DAYS}일 동안 운영되어 양쪽 모두 종료됐어요 · 두 계정 합계 ${value}, 시작 대비 {result} · 돈을 돌려받으려면 이 임무를 삭제하세요"
        },
        "closed_loss": {
            "text": "손실 한도 {limit}%에 도달해 양쪽 모두 종료됐어요 · 두 계정 합계 ${value}, 시작 대비 {result} · 돈을 돌려받으려면 이 임무를 삭제하세요"
        },
        "closed_moved": {
            "text": "{MARKET} 가격이 헤지 진입 지점에서 크게 움직여 한쪽 증거금의 절반에 이르렀기 때문에, 청산 전에 양쪽 모두 종료했어요 · 두 계정 합계 ${value}, 시작 대비 {result} · 돈을 돌려받으려면 이 임무를 삭제하고, 계속하려면 새로 등록하세요"
        },
        "closed_unhedged": {
            "text": "Hyperliquid가 헤지를 받지 않아서({why}) Ondo 쪽도 종료했어요 · 두 계정 합계 ${value}, 시작 대비 {result} · 돈을 돌려받으려면 이 임무를 삭제하세요"
        },
        "closed_gone": {
            "text": "Ondo 쪽 포지션이 더 이상 없어서 Hyperliquid 쪽도 종료했어요 · 두 계정 합계 ${value}, 시작 대비 {result} · 돈을 돌려받으려면 이 임무를 삭제하세요"
        },
        "open_failed": {
            "text": "Ondo가 진입 주문을 받지 않았어요 · {why} · 두 거래소 모두 열린 포지션은 없어요 · 돈을 돌려받으려면 이 임무를 삭제하세요"
        },
        "ondo_unfunded": {
            "text": "돈이 Ondo에 도착하지 않았어요 · {why} · 아무것도 열지 않았어요 · 돈을 돌려받으려면 이 임무를 삭제하세요"
        },
        "hl_unfunded": {
            "text": "돈이 Hyperliquid에 도착하지 않았어요 · {why} · 아무것도 열지 않았어요 · 돈을 돌려받으려면 이 임무를 삭제하세요"
        },
        "needs_auto": {
            "text": "이 임무의 지갑은 스스로 서명하지 않아서 두 거래소를 맞춰 유지할 수 없어요 · 전용 지갑과 자동 실행으로 다시 등록하세요"
        },
        "main_wallet": {
            "text": "이 헤지는 전용 지갑에서만 실행되고, 메인 지갑에서는 실행되지 않아요 · 새 지갑으로 다시 등록하세요"
        },
        "bad_settings": {
            "text": "이 임무는 실행할 수 없어요: {why}"
        }
    },
    "zh": {
        "opened_long": {
            "text": "对冲已开仓：在 Ondo 以约 ${price} 做多 {size} {MARKET}，并在 Hyperliquid 反向持有同等规模 · 每边仓位 ${position}，各投入你的 ${margin}",
            "push": "Ondo 与 Hyperliquid 对冲已开仓"
        },
        "opened_short": {
            "text": "对冲已开仓：在 Ondo 以约 ${price} 做空 {size} {MARKET}，并在 Hyperliquid 反向持有同等规模 · 每边仓位 ${position}，各投入你的 ${margin}",
            "push": "Ondo 与 Hyperliquid 对冲已开仓"
        },
        "closed_time": {
            "text": "对冲已运行 {RUN_DAYS} 天，两边均已平仓 · 两个账户共有 ${value}，较开始时 {result} · 删除此任务即可把资金转回"
        },
        "closed_loss": {
            "text": "已在你设定的 {limit}% 亏损上限处平掉两边 · 两个账户共有 ${value}，较开始时 {result} · 删除此任务即可把资金转回"
        },
        "closed_moved": {
            "text": "{MARKET} 价格较开仓时大幅变动，已吃掉一边一半的保证金，因此在强平前平掉了两边 · 两个账户共有 ${value}，较开始时 {result} · 删除此任务即可把资金转回，如需继续请新建一个"
        },
        "closed_unhedged": {
            "text": "Hyperliquid 未接受对冲（{why}），因此 Ondo 一边也已平仓 · 两个账户共有 ${value}，较开始时 {result} · 删除此任务即可把资金转回"
        },
        "closed_gone": {
            "text": "Ondo 一边已不再持仓，因此 Hyperliquid 一边也已平仓 · 两个账户共有 ${value}，较开始时 {result} · 删除此任务即可把资金转回"
        },
        "open_failed": {
            "text": "Ondo 未接受开仓 · {why} · 两个平台均无持仓 · 删除此任务即可把资金转回"
        },
        "ondo_unfunded": {
            "text": "资金未到达 Ondo · {why} · 未开任何仓位 · 删除此任务即可把资金转回"
        },
        "hl_unfunded": {
            "text": "资金未到达 Hyperliquid · {why} · 未开任何仓位 · 删除此任务即可把资金转回"
        },
        "needs_auto": {
            "text": "此任务的钱包无法自动签名，无法让两个平台保持同步 · 请用独立钱包并开启自动执行重新创建"
        },
        "main_wallet": {
            "text": "此对冲只在独立钱包中运行，从不使用你的主钱包 · 请用新钱包重新创建"
        },
        "bad_settings": {
            "text": "此任务无法运行：{why}"
        }
    }
}

SEPARATOR = " · "
PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_language = None
#: Values that are a result: shown with their sign, "+$1.77" or "-$10.73".
SIGNED = {"result", "pnl", "total"}


def speaks():
    """The language this duty speaks for good: LANGUAGE as filed (the chat's), else the owner's
    app language, else English."""
    asked = str(PARAMS.get("LANGUAGE") or "").strip().lower()[:2]
    if asked in WORDS:
        return asked
    try:
        me = bevo.read("/me") or {}
        locale = str((me.get("user") or me).get("locale") or "").strip().lower()[:2]
    except Exception:  # noqa: BLE001 - not knowing the app's language is English, never a failed run
        locale = ""
    return locale if locale in WORDS else "en"


def shown(value):
    """A number as Butler's own note templates show it: 1,234, 12.5, 0.0016."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    if float(value).is_integer():
        return format(int(value), ",")
    places = 2 if abs(value) >= 1 else 4
    return format(round(value, places), ",.%df" % places).rstrip("0").rstrip(".")


def fill(template, values):
    """`{name}` filled from `values`. A " · " part naming a value that is unknown (None or "") is
    left out, not guessed: the way Butler fills a template."""
    parts = []
    for part in template.split(SEPARATOR):
        names = PLACEHOLDER.findall(part)
        if any(values.get(name) in (None, "") for name in names):
            continue
        text = PLACEHOLDER.sub(lambda m: shown(values[m.group(1)]), part).strip()
        if text:
            parts.append(text)
    return SEPARATOR.join(parts)


def worded(name, values):
    global _language
    if _language is None:
        _language = speaks()
    entry = WORDS[_language].get(name) or WORDS["en"][name]
    values = {**PARAMS, "MARKET": MARKET, **values}
    values.update({k: signed(v) for k, v in values.items() if k in SIGNED and isinstance(v, (int, float))})
    return fill(entry["text"], values), fill(entry.get("push") or "", values) or None


def tell(name, quiet=False, **values):
    """One note to the owner, in the duty's language, with the line its lock screen shows."""
    text, push = worded(name, values)
    return bevo.notify(text, quiet=quiet, push=push)


def tell_done(name, **values):
    """The note a finished duty ends with. Its push is Butler's own "done" line, in the duty's
    language, so these notes have none."""
    bevo.done(worded(name, values)[0])


def signed(number):
    """A result with its sign, "+$1.77" or "-$10.73": no word to translate."""
    return ("+$" if number >= 0 else "-$") + format(abs(round(number, 2)), ",.2f")

DEPOSIT_OVER = 1.05      # each venue gets its margin plus this, for the bridge and the venue's fees
HL_MIN_USD = 15          # Hyperliquid opens or adds nothing smaller
MARGIN_LOST = 0.5        # close both once a move has taken this share of one side's margin
SETUP_WAIT_S = 3 * 3600  # both venues funded by then, or it ends with nothing opened
SETTLE_WAIT_S = 20
HELPER_TIMEOUT_S = 300
UNCLEAR_LIMIT = 10
OPEN_TRIES = 5           # Ondo opens that filled nothing before it gives up
HEDGE_TRIES = 3          # hedges Hyperliquid refused in a row before the Ondo side is closed too
UNCLEAR = "no clear answer from the Ondo helper"
NOT_SIGNED = "the duty's wallet did not sign it"
BASE, HYPERLIQUID = "8453", "1337"


def num(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def plain(value):
    """A figure as a command takes it: 20, 0.00012, never 20.0 or 1.2e-04."""
    value = round(float(value), 8)
    if value == int(value):
        return str(int(value))
    text = repr(value)
    if "e" in text or "E" in text:
        text = ("%.8f" % value).rstrip("0").rstrip(".")
    return text


def setting(name, default=None):
    value = num(PARAMS.get(name))
    return default if value is None else value


SCRIPTS = str(PARAMS.get("ONDO_SCRIPTS") or "").rstrip("/")
HELPER = SCRIPTS + "/ondo.py"
MARKET = str(PARAMS.get("MARKET") or "").strip().upper()
ONDO_MARKET = MARKET + "-USD.P"
ONDO_SIDE = str(PARAMS.get("ONDO_SIDE") or "short").strip().lower()
SIGN = 1 if ONDO_SIDE == "long" else -1  # sizes are signed, + is long; Hyperliquid holds the other way
MARGIN = setting("MARGIN_USD")
LEVERAGE = setting("LEVERAGE", 2)
MAX_LOSS = setting("MAX_LOSS_PCT", 3)
RUN_DAYS = setting("RUN_DAYS")


def settings_problem():
    if not SCRIPTS or not os.path.isfile(HELPER):
        return "the Ondo helper is not at %s" % (HELPER if SCRIPTS else "ONDO_SCRIPTS (empty)")
    if MARKET not in ("BTC", "ETH"):
        return "MARKET is BTC or ETH"
    if ONDO_SIDE not in ("long", "short"):
        return "ONDO_SIDE is long or short"
    if MARGIN is None or MARGIN < 50:
        return "MARGIN_USD is at least 50"
    if LEVERAGE != int(LEVERAGE) or not 1 <= LEVERAGE <= 5:
        return "LEVERAGE is a whole number from 1 to 5"
    if not 0 < MAX_LOSS < 100:
        return "MAX_LOSS_PCT is between 0 and 100"
    if RUN_DAYS is not None and RUN_DAYS <= 0:
        return "RUN_DAYS is above 0"
    return None


def next_step():
    """A number no earlier order of this duty carried, saved before the order it names is sent."""
    n = int(bevo.state.get("n") or 0) + 1
    bevo.state["n"] = n
    return n


def unclear(what, why):
    """No clear answer: do nothing this tick. Returns None."""
    n = int(bevo.state.get("unclear") or 0) + 1
    bevo.state["unclear"] = n
    bevo.log("%s: %s (%d in a row)" % (what, why, n))
    if n % UNCLEAR_LIMIT == 0:
        # Told once in ten, never every tick: failures in a row pause a duty, and a paused duty
        # watches neither side.
        bevo.fail("%s: %s, %d checks in a row" % (what, why, n))
    bevo.status("unclear")
    return None


def ondo(*args):
    """One helper command -> (answer, None) on exit 0, else (None, why): the helper's own `error:`
    line, NOT_SIGNED, or UNCLEAR when nothing readable came back."""
    r = bevo.run(["python3", HELPER, *[str(a) for a in args]], timeout=HELPER_TIMEOUT_S)
    if r.exit_code == 0 and isinstance(r.raw, dict):
        # Still asking for an approval: nothing happened at Ondo.
        return (None, NOT_SIGNED) if r.raw.get("needsApproval") else (r.raw, None)
    if r.exit_code == 1:
        for line in reversed((r.stderr or "").splitlines()):
            if line.startswith("error: "):
                return None, line[len("error: "):].strip()[:300]
    return None, UNCLEAR


def send_ondo(kind, *args):
    """One order to Ondo under a key of its own. Its answer decides nothing: the next read of the
    account does."""
    # Ondo takes a client order id of at most 64 characters; a duty id is a 36-character uuid.
    got, why = ondo(*args, "--key", "dn:%s:%s:%d" % (bevo.SERVICE_ID, kind, next_step()))
    if got is None:
        bevo.state["ondo_why"] = why[:120]
        bevo.log("Ondo %s: %s" % (kind, why))


def read_ondo():
    """The Ondo account: what it is worth and this market's position. None when it cannot be read:
    an unreadable account is never taken for an empty one."""
    got, why = ondo("account")
    equity = num((got or {}).get("equityUsd"))
    if equity is None:
        return unclear("Ondo account", why or "not readable")
    size, mark = 0.0, None
    for p in got.get("positions") or []:
        if p.get("market") == ONDO_MARKET:
            size, mark = num(p.get("size")), num(p.get("markPrice"))
            if size is None or not mark:
                return unclear("Ondo position", "no size or price")
            size = abs(size) if p.get("side") == "long" else -abs(size)
    return {"equity": equity, "size": size, "mark": mark}


def read_hyperliquid():
    """(what the duty wallet's Hyperliquid account is worth, this market's position), or None."""
    r = bevo.run(["acp", "trade", "hl-status", "--json"], timeout=60)
    raw = r.raw if r.exit_code == 0 and isinstance(r.raw, dict) else {}
    value = num(raw.get("accountValue"))
    # An answer with no `wallet` is the owner's main account, which this duty never trades.
    if value is None or not raw.get("wallet"):
        return unclear("Hyperliquid account", "not readable")
    size = 0.0
    for p in raw.get("positions") or []:
        if str(p.get("token") or "").upper() == MARKET:
            size = num(p.get("size"))
            if size is None:
                return unclear("Hyperliquid position", "no size")
    return value, size


def settle(wait=0):
    """Ask what became of the Hyperliquid orders. True once none is still out: until then nothing
    more is sent there, since a read of the account may not show them yet."""
    for done in bevo.orders.settle(wait=wait):
        if done.fate == "bought":
            bevo.state["hl_fails"] = 0
        elif done.fate in ("refused", "dropped"):
            bevo.state.update(hl_fails=int(bevo.state.get("hl_fails") or 0) + 1,
                              hl_why=str(done.reason or done.fate)[:120])
            bevo.log("Hyperliquid %s %s: %s" % (done.ref, done.fate, done.reason))
    out = bevo.orders.open
    return not (out.placed or out.queued)


def trade_ondo(kind, *args):
    """Send Ondo one order that fills now or not at all, then read the account again: what it holds
    afterwards is the answer, whatever the command said."""
    send_ondo(kind, *args)
    return read_ondo()


def follow(ondo_size, hl_size, mark):
    """Make Hyperliquid hold what Ondo holds, the other way. The only place that leg is traded."""
    gap = -ondo_size - hl_size
    if not gap or (ondo_size and abs(gap) * mark < HL_MIN_USD):
        return
    argv = ["acp", "trade", "--side", "long" if gap > 0 else "short", "--token", MARKET]
    if hl_size and (gap > 0) != (hl_size > 0):
        # Against what it holds: a reduce-only close in the asset, never past the position.
        argv += ["--size", plain(min(abs(gap), abs(hl_size))), "--reduce-only"]
    else:
        argv += ["--amount-usdc", plain(round(abs(gap) * mark, 2)), "--leverage", str(int(LEVERAGE))]
    bevo.orders.place("hedge:%d" % next_step(), argv)
    settle(SETTLE_WAIT_S)


def set_up():
    """True once Ondo and Hyperliquid each hold the margin. Ondo's deposit leaves the wallet first;
    Hyperliquid's is sent once it has, so the two never reach for the same dollars. Nothing is
    open yet, so this is the one phase that may end the duty."""
    state = bevo.state
    if not state.get("setup_at"):
        state["setup_at"] = time.time()
    late = time.time() - state["setup_at"] > SETUP_WAIT_S
    deposit = plain(round(MARGIN * DEPOSIT_OVER, 2))
    # The open's fee comes out of the same balance as its margin.
    need = plain(math.ceil(MARGIN * (1 + 0.001 * LEVERAGE) * 100) / 100)
    got, why = ondo("ready", "--need", need, "--deposit", deposit, "--key", "dn:%s:setup" % bevo.SERVICE_ID,
                    "--accept-terms")
    if got is None:
        if why == NOT_SIGNED:
            tell_done("needs_auto")
        if why == UNCLEAR:
            unclear("Ondo setup", why)
        else:
            bevo.fail("Ondo setup: %s" % why)
        return False
    if got.get("walletScope") == "main":
        tell_done("main_wallet")
    ready = got.get("status")
    if ready == "deposit_card" or bevo.orders.open.approval:
        tell_done("needs_auto")  # a card is with the owner: this wallet does not sign by itself
    if ready in ("deposit_failed", "short") or (late and ready != "ready"):
        tell_done("ondo_unfunded", why=got.get("why") or "Ondo had not credited the deposit in time")
    if ready not in ("signing_in", "withdrawal_address", "waiting_funds"):
        # Sent once, by its ref. From Base by name: left to choose, the route could take the USDC
        # that is on its way to Ondo through Ethereum.
        if bevo.orders.place("fund", ["acp", "trade", "--token-in", "usdc", "--amount-in", deposit, "--chain-in",
                                      BASE, "--token-out", "usdc", "--chain-out", HYPERLIQUID]) != "known":
            settle(SETTLE_WAIT_S)
        if state.get("hl_fails"):
            tell_done("hl_unfunded", why=state.get("hl_why") or "the deposit was refused")
        hl = read_hyperliquid()
        if hl is None:
            return False
        if hl[0] >= MARGIN and ready == "ready":
            return True
        if hl[0] < MARGIN and late:
            tell_done("hl_unfunded", why="Hyperliquid had not credited the deposit in time")
    state["unclear"] = 0
    bevo.status("funding")
    return False


def open_ondo():
    """The Ondo side, opened at the market inside the helper's price bound. Returns the account
    as it then stands, or None when it could not be read or nothing filled."""
    now = trade_ondo("open", "open", "--market", MARKET, "--side", ONDO_SIDE, "--margin", plain(MARGIN),
                     "--leverage", str(int(LEVERAGE)))
    if now is None or now["size"] * SIGN > 0:
        return now
    tries = int(bevo.state.get("open_tries") or 0) + 1
    bevo.state["open_tries"] = tries
    if tries >= OPEN_TRIES:
        tell_done("open_failed", why=bevo.state.get("ondo_why") or "nothing filled inside the price bound")
    bevo.status("opening")
    return None


def run(now, hl):
    state = bevo.state
    value, hl_size = hl
    if state.get("base") is None:
        # What the two accounts are worth before anything opens: every fee and funding payment
        # after this shows up as a change in it, which is what the loss limit measures.
        state.update(base=round(now["equity"] + value, 2), started=time.time())
    held = now["size"] * SIGN
    if state.get("size") is None:
        if held <= 0:
            now = open_ondo()
            if now is None:
                return
            held = now["size"] * SIGN
        # What Ondo filled is the hedge's size, and its price is where a move is measured from.
        state.update(size=held, entry=now["mark"])
    size = state["size"]

    why = None
    if held <= 0:
        why = "gone"
    elif RUN_DAYS is not None and time.time() - state["started"] >= RUN_DAYS * 86400:
        why = "time"
    elif state["base"] - (now["equity"] + value) >= state["base"] * MAX_LOSS / 100:
        why = "loss"
    elif int(state.get("hl_fails") or 0) >= HEDGE_TRIES:
        why = "unhedged"
    elif abs(now["mark"] / state["entry"] - 1) * LEVERAGE >= MARGIN_LOST:
        why = "moved"
    if why:
        state.update(phase="close", why=why)
        close(now, hl)
        return

    follow(now["size"], hl_size, now["mark"])
    if not state.get("told") and abs(now["size"] + hl_size) * now["mark"] < HL_MIN_USD:
        state["told"] = True  # said once Hyperliquid is seen holding the other side
        worth = round(size * state["entry"], 2)
        told = dict(size=size, price=state["entry"], position=worth, margin=round(worth / LEVERAGE, 2))
        if ONDO_SIDE == "long":
            tell("opened_long", **told)
        else:
            tell("opened_short", **told)
    bevo.status("holding", size=held)


def close(now, hl):
    state = bevo.state
    value, hl_size = hl
    if now["size"]:
        now = trade_ondo("close", "close", "--market", MARKET)
        if now is None:
            return
    if not now["size"] and not hl_size:
        finish(round(now["equity"] + value, 2))
    follow(now["size"], hl_size, now["mark"])
    checks = int(state.get("closing") or 0) + 1
    state["closing"] = checks
    if checks % UNCLEAR_LIMIT == 0:
        bevo.fail("still closing after %d checks: Ondo holds %s and Hyperliquid %s" %
                  (checks, plain(now["size"]), plain(hl_size)))
    bevo.status("closing")


def finish(value):
    """Both sides are flat. The cash stays at the two venues: deleting the duty brings it home."""
    why, result = bevo.state.get("why"), round(value - bevo.state["base"], 2)
    bevo.state["phase"] = "done"
    if why == "time":
        tell_done("closed_time", value=value, result=result)
    elif why == "loss":
        tell_done("closed_loss", value=value, result=result, limit=MAX_LOSS)
    elif why == "moved":
        tell_done("closed_moved", value=value, result=result)
    elif why == "unhedged":
        tell_done("closed_unhedged", value=value, result=result, why=bevo.state.get("hl_why") or "it was refused")
    else:
        tell_done("closed_gone", value=value, result=result)


def step():
    phase = bevo.state.get("phase") or "setup"
    if phase == "done":
        return
    if phase == "setup":
        problem = settings_problem()
        if problem:
            tell_done("bad_settings", why=problem)
    settled = settle()
    if phase == "setup":
        if not set_up():
            return
        phase = "run"
        bevo.state["phase"] = phase
    if not settled:
        unclear("Hyperliquid order", "still out")
        return
    now = read_ondo()
    hl = read_hyperliquid() if now is not None else None
    if hl is None:
        return
    bevo.state["unclear"] = 0
    if phase == "run":
        run(now, hl)
    else:
        close(now, hl)


# Set up at once: the first tick can be a minute after the owner approved.
step()

for tick in bevo.ticks():
    step()
