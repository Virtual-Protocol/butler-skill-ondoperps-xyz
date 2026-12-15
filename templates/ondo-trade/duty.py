"""Trade one Ondo Perps market from the duty's wallet: open on the owner's entry rule, let Ondo close it at
their target or stop, and repeat up to MAX_TRADES times.

Setup starts the moment the program does (the owner's funding card approved), not on the first tick:
the helper's `ready` signs the wallet in, sends one deposit when the account is short, and waits for
Ondo's credit. Each trade opens in one `open --margin` with the take profit and stop loss attached at
Ondo, so they close it even while this duty is paused. ENTRY waits for a price first (`below` or
`above` ENTRY_PRICE); CLOSE_AFTER_HOURS closes a trade still open after that long.

Every open and close carries its own key. An answer that is not a clear success is looked up at Ondo
by that key (`order --key`) before anything is sent again, so one open never becomes two.

Settings: ONDO_SCRIPTS, MARKET, SIDE, MARGIN_USD, LEVERAGE, ENTRY, ENTRY_PRICE, TAKE_PROFIT_PCT,
STOP_LOSS_PCT, PCT_OF, CLOSE_AFTER_HOURS, MAX_TRADES, DEPOSIT_USD.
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
        "main_wallet": {
            "text": "Trading your own Ondo account from your main wallet",
            "push": "Trading Ondo from your main wallet"
        },
        "deposited": {
            "text": "Sent ${amount} USDC to Ondo · lands in about 5 min"
        },
        "opened_long": {
            "text": "Trade {trade}: long {size} {MARKET} at ${price} · ${margin} margin · liquidation ${liq}",
            "push": "Ondo trade {trade} opened: long {MARKET}"
        },
        "opened_short": {
            "text": "Trade {trade}: short {size} {MARKET} at ${price} · ${margin} margin · liquidation ${liq}",
            "push": "Ondo trade {trade} opened: short {MARKET}"
        },
        "closed_one": {
            "text": "Trade {trade} closed: {pnl} after fees · {left} to go",
            "push": "Ondo trade {trade} closed: {pnl}"
        },
        "closed": {
            "text": "All {trades} trade(s) done: {total} · delete this duty to withdraw"
        },
        "closed_main": {
            "text": "All {trades} trade(s) done: {total} · the cash stays at Ondo"
        },
        "already_holding": {
            "text": "You already hold {market} at Ondo · this duty won't trade beside it"
        },
        "short": {
            "text": "Ondo has ${available}, a trade needs ${need} · delete this duty to withdraw"
        },
        "not_opened": {
            "text": "Nothing opened · {why}"
        },
        "needs_auto": {
            "text": "This wallet can't sign by itself · file again with auto-execute"
        },
        "bad_settings": {
            "text": "Can't run: {why}"
        }
    },
    "ko": {
        "main_wallet": {
            "text": "메인 지갑으로 내 Ondo 계정에서 거래해요",
            "push": "메인 지갑으로 Ondo 거래 중"
        },
        "deposited": {
            "text": "Ondo로 ${amount} USDC를 보냈어요 · 약 5분 뒤 도착해요"
        },
        "opened_long": {
            "text": "거래 {trade}: {MARKET} {size} 롱 진입, 가격 ${price} · 증거금 ${margin} · 청산가 ${liq}",
            "push": "Ondo 거래 {trade} 진입: {MARKET} 롱"
        },
        "opened_short": {
            "text": "거래 {trade}: {MARKET} {size} 숏 진입, 가격 ${price} · 증거금 ${margin} · 청산가 ${liq}",
            "push": "Ondo 거래 {trade} 진입: {MARKET} 숏"
        },
        "closed_one": {
            "text": "거래 {trade} 종료: 수수료 반영 후 {pnl} · 남은 거래 {left}회",
            "push": "Ondo 거래 {trade} 종료: {pnl}"
        },
        "closed": {
            "text": "거래 {trades}회 모두 완료: {total} · 출금하려면 이 임무를 삭제하세요"
        },
        "closed_main": {
            "text": "거래 {trades}회 모두 완료: {total} · 현금은 Ondo에 그대로 있어요"
        },
        "already_holding": {
            "text": "이미 Ondo에서 {market} 포지션을 보유 중이에요 · 이 임무는 그 옆에서 거래하지 않아요"
        },
        "short": {
            "text": "Ondo 잔액 ${available}, 거래에 필요한 금액 ${need} · 출금하려면 이 임무를 삭제하세요"
        },
        "not_opened": {
            "text": "포지션을 열지 않았어요 · {why}"
        },
        "needs_auto": {
            "text": "이 지갑은 스스로 서명할 수 없어요 · 자동 실행으로 다시 등록하세요"
        },
        "bad_settings": {
            "text": "실행할 수 없어요: {why}"
        }
    },
    "zh": {
        "main_wallet": {
            "text": "正在用你的主钱包交易你自己的 Ondo 账户",
            "push": "正在用主钱包交易 Ondo"
        },
        "deposited": {
            "text": "已向 Ondo 转入 ${amount} USDC · 约 5 分钟到账"
        },
        "opened_long": {
            "text": "第 {trade} 笔交易：做多 {size} {MARKET}，价格 ${price} · 保证金 ${margin} · 强平价 ${liq}",
            "push": "Ondo 第 {trade} 笔交易已开仓：做多 {MARKET}"
        },
        "opened_short": {
            "text": "第 {trade} 笔交易：做空 {size} {MARKET}，价格 ${price} · 保证金 ${margin} · 强平价 ${liq}",
            "push": "Ondo 第 {trade} 笔交易已开仓：做空 {MARKET}"
        },
        "closed_one": {
            "text": "第 {trade} 笔交易已平仓：扣除手续费后 {pnl} · 还剩 {left} 笔",
            "push": "Ondo 第 {trade} 笔交易已平仓：{pnl}"
        },
        "closed": {
            "text": "全部 {trades} 笔交易已完成：{total} · 删除此任务即可提现"
        },
        "closed_main": {
            "text": "全部 {trades} 笔交易已完成：{total} · 资金留在 Ondo"
        },
        "already_holding": {
            "text": "你已在 Ondo 持有 {market} · 此任务不会与它同时交易"
        },
        "short": {
            "text": "Ondo 余额 ${available}，一笔交易需要 ${need} · 删除此任务即可提现"
        },
        "not_opened": {
            "text": "未开仓 · {why}"
        },
        "needs_auto": {
            "text": "此钱包无法自动签名 · 请开启自动执行后重新创建"
        },
        "bad_settings": {
            "text": "无法运行：{why}"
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

SCRIPTS = str(PARAMS.get("ONDO_SCRIPTS") or "").rstrip("/")
HELPER = SCRIPTS + "/ondo.py"
MARKET = str(PARAMS.get("MARKET") or "").strip()
SIDE = str(PARAMS.get("SIDE") or "").strip().lower()
ENTRY = str(PARAMS.get("ENTRY") or "now").strip().lower()
PCT_OF = str(PARAMS.get("PCT_OF") or "margin").strip().lower()

HELPER_TIMEOUT_S = 300
UNCLEAR_LIMIT = 10
OPEN_REFUSALS_LIMIT = 5
UNCLEAR = "no clear answer from the Ondo helper"


def num(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def cents_up(value):
    return math.ceil(round(value * 100, 6)) / 100


def plain(value):
    """A figure as the helper takes it: 20, 0.00012, never 20.0 or 1.2e-04."""
    if float(value) == int(float(value)):
        return str(int(float(value)))
    text = repr(float(value))
    if "e" in text or "E" in text:
        text = ("%.12f" % float(value)).rstrip("0").rstrip(".")
    return text


MARGIN = num(PARAMS.get("MARGIN_USD"))
LEVERAGE = num(PARAMS.get("LEVERAGE"))
ENTRY_PRICE = num(PARAMS.get("ENTRY_PRICE"))
TAKE_PROFIT = num(PARAMS.get("TAKE_PROFIT_PCT"))
STOP_LOSS = num(PARAMS.get("STOP_LOSS_PCT"))
CLOSE_AFTER = num(PARAMS.get("CLOSE_AFTER_HOURS"))
MAX_TRADES = num(PARAMS.get("MAX_TRADES"))
MAX_TRADES = 1 if MAX_TRADES is None else MAX_TRADES
DEPOSIT = num(PARAMS.get("DEPOSIT_USD"))
# The open's fee comes out of the same balance as its margin.
NEED = cents_up(MARGIN * (1 + 0.001 * (LEVERAGE or 1))) if MARGIN else None


def key_for(kind, n):
    # Ondo takes a client order id of at most 64 characters; a duty id is a 36-character uuid.
    return "ot:%s:%s:%d" % (bevo.SERVICE_ID, kind, n)


def ondo(*args):
    """One helper command -> (answer, None) on exit 0, else (None, why): the helper's own `error:`
    line, or UNCLEAR when nothing readable came back. Even an `error:` line can follow a request Ondo
    received, so an open or close is never judged on it: it is looked up by its key."""
    r = bevo.run(["python3", HELPER, *[str(a) for a in args]], timeout=HELPER_TIMEOUT_S)
    if r.exit_code == 0 and isinstance(r.raw, dict):
        return r.raw, None
    if r.exit_code == 1:
        for line in reversed((r.stderr or "").splitlines()):
            if line.startswith("error: "):
                return None, line[len("error: "):].strip()[:300]
    return None, UNCLEAR


def unclear(what, why):
    """No clear answer: wait for the next tick, and fail only once it keeps happening."""
    n = int(bevo.state.get("unclear") or 0) + 1
    bevo.state["unclear"] = n
    bevo.log("%s: %s (%d in a row)" % (what, why, n))
    if n >= UNCLEAR_LIMIT:
        bevo.fail("%s: %s, %d checks in a row" % (what, why, n))
    bevo.status("unclear")


def settings_problem():
    if not SCRIPTS or not os.path.isfile(HELPER):
        return "the Ondo helper is not at %s" % (HELPER if SCRIPTS else "ONDO_SCRIPTS (empty)")
    if not MARKET:
        return "MARKET is empty"
    if SIDE not in ("long", "short"):
        return "SIDE is long or short"
    if MARGIN is None or MARGIN < 1:
        return "MARGIN_USD is at least 1"
    if LEVERAGE is None or LEVERAGE < 1 or LEVERAGE != int(LEVERAGE):
        return "LEVERAGE is a whole number of at least 1"
    if ENTRY not in ("now", "below", "above"):
        return "ENTRY is now, below or above"
    if ENTRY != "now" and (ENTRY_PRICE is None or ENTRY_PRICE <= 0):
        return "ENTRY_PRICE is the price to wait for"
    if PCT_OF not in ("margin", "price"):
        return "PCT_OF is margin or price"
    for name, value in (("TAKE_PROFIT_PCT", TAKE_PROFIT), ("STOP_LOSS_PCT", STOP_LOSS), ("CLOSE_AFTER_HOURS", CLOSE_AFTER)):
        if value is not None and value <= 0:
            return "%s is above 0" % name
    if TAKE_PROFIT is None and STOP_LOSS is None and CLOSE_AFTER is None:
        return "a trade needs a way out: TAKE_PROFIT_PCT, STOP_LOSS_PCT or CLOSE_AFTER_HOURS"
    if MAX_TRADES < 1 or MAX_TRADES != int(MAX_TRADES):
        return "MAX_TRADES is a whole number of at least 1"
    if DEPOSIT is not None and DEPOSIT < MARGIN:
        return "DEPOSIT_USD is at least MARGIN_USD"
    return None


def set_up():
    """True once the account is signed in and holds NEED to trade with (the helper's `ready`)."""
    args = ["ready", "--need", plain(NEED), "--key", key_for("setup", 0), "--accept-terms"]
    if DEPOSIT is not None:
        args += ["--deposit", plain(DEPOSIT)]
    got, why = ondo(*args)
    if got is None:
        if why == UNCLEAR:
            unclear("Ondo setup", why)
        else:
            bevo.fail("Ondo setup: %s" % why)
        return False
    if got.get("walletScope") and not bevo.state.get("scope"):
        bevo.state["scope"] = got["walletScope"]
        if got["walletScope"] == "main":
            tell("main_wallet")
    status = got.get("status")
    if status == "ready":
        return True
    if status == "short":
        tell_done("short", available=got.get("availableUsd"), need=got.get("needUsd"))
        return False
    if status == "deposit_failed":
        tell_done("not_opened", why=got.get("why") or "the deposit to Ondo failed")
        return False
    if status in ("depositing", "crediting") and not bevo.state.get("deposit_told") and got.get("depositUsd"):
        bevo.state["deposit_told"] = True
        tell("deposited", amount=got["depositUsd"], quiet=True)
    # The helper's setup steps, folded into the few lines the owner reads.
    if status in ("signing_in", "deposit_card") or (status == "withdrawal_address" and got.get("needsApproval")):
        bevo.status("approval")
    elif status == "waiting_funds":
        bevo.status("waiting_funds")
    elif status in ("depositing", "crediting", "bridging"):
        bevo.status("funding")
    else:
        bevo.status("starting")
    return False


def entry_met():
    if ENTRY == "now":
        return True
    got, why = ondo("market", "--market", MARKET)
    price = num((got or {}).get("price"))
    if price is None:
        unclear("Ondo price", why or "no price")
        return False
    if (price <= ENTRY_PRICE) if ENTRY == "below" else (price >= ENTRY_PRICE):
        return True
    bevo.status("waiting_entry", price=price)
    return False


def trades_done():
    return int(bevo.state.get("trades") or 0)


def try_open():
    held, why = ondo("position", "--market", MARKET)
    if held is None:
        unclear("Ondo position", why)
        return
    if held.get("held"):
        # Only on the owner's main wallet: a position this duty did not open is never added to.
        tell_done("already_holding", market=held.get("market") or MARKET)
        return
    n = int(bevo.state.get("open_try") or 0)
    pending = {"key": key_for("open", n), "at": time.time()}
    bevo.state["open_pending"] = pending
    args = ["open", "--market", MARKET, "--side", SIDE, "--margin", plain(MARGIN), "--leverage", str(int(LEVERAGE)),
            "--pct-of", PCT_OF, "--key", pending["key"]]
    if TAKE_PROFIT is not None:
        args += ["--take-profit-pct", plain(TAKE_PROFIT)]
    if STOP_LOSS is not None:
        args += ["--stop-loss-pct", plain(STOP_LOSS)]
    answer, why = ondo(*args)
    if answer is not None and answer.get("needsApproval"):
        tell_done("needs_auto")
        return
    if answer is not None and answer.get("done"):
        take_open(answer)
        return
    if why and "Nothing was sent" in why:
        # Refused before anything reached Ondo: the same key is free for the next tick.
        bevo.state["open_pending"] = None
        bevo.log("not opened: %s" % why)
        bevo.status("not_open")
        return
    bevo.state["open_pending"] = {**pending, "why": why}
    check_open()


def take_open(row):
    pending = bevo.state["open_pending"]
    if str(row.get("status") or "") in ("open", "pending", "untriggered"):
        bevo.status("opening")  # not settled yet: `order --key` on the next tick
        return
    bevo.state.update(open_pending=None, unclear=0, open_try=int(bevo.state.get("open_try") or 0) + 1)
    filled = num(row.get("filledSize")) or 0
    if filled <= 0:
        bevo.status("retrying")  # nothing traded inside the price bound: a new quote and key next tick
        return
    price = num(row.get("avgFillPrice")) or num(row.get("price"))
    position = row.get("position") if isinstance(row.get("position"), dict) else {}
    lev = int(num(row.get("leverage")) or LEVERAGE)
    bevo.state["opened"] = {"size": filled, "price": price, "at": pending["at"], "leverage": lev}
    bevo.state.setdefault("first_at", pending["at"])
    worth = round(filled * price, 2) if price else None
    told = dict(size=filled, price=price, position=worth, margin=round(worth / lev, 2) if worth else None,
                liq=num(position.get("liquidationPrice")), trade=trades_done() + 1)
    if SIDE == "long":
        tell("opened_long", **told)
    else:
        tell("opened_short", **told)
    bevo.status("holding", pct=0)


def check_open():
    """What an open under the pending key did, asked of Ondo by that key."""
    pending = bevo.state["open_pending"]
    row, why = ondo("order", "--key", pending["key"])
    if row is None:
        unclear("Ondo order %s" % pending["key"], why)
        return
    if row.get("found"):
        take_open(row)
        return
    refusals = int(bevo.state.get("open_refusals") or 0) + 1
    bevo.state.update(open_pending=None, unclear=0, open_refusals=refusals,
                      open_try=int(bevo.state.get("open_try") or 0) + 1)
    reason = pending.get("why") or "refused"
    bevo.log("open %s placed nothing: %s" % (pending["key"], reason))
    if refusals >= OPEN_REFUSALS_LIMIT:
        tell_done("not_opened", why=("Ondo refused the open: " + reason)[:160])
        return
    bevo.status("retrying")


def send_close(pos):
    """Close what this trade opened, at the market: CLOSE_AFTER_HOURS has passed."""
    pending = bevo.state.get("close_pending")
    if pending:
        row, why = ondo("order", "--key", pending["key"])
        if row is None:
            unclear("Ondo order %s" % pending["key"], why)
            return
        if row.get("found") and str(row.get("status") or "") in ("open", "pending", "untriggered"):
            bevo.status("closing")
            return
    n = int(bevo.state.get("close_try") or 0)
    bevo.state.update(close_pending={"key": key_for("close", n)}, close_try=n + 1)
    args = ["close", "--market", MARKET, "--key", key_for("close", n)]
    if bevo.state.get("scope") == "main":
        # On the owner's own account, only what this duty opened.
        args += ["--size", plain(min(abs(num(pos.get("size")) or 0), float(bevo.state["opened"]["size"])))]
    answer, why = ondo(*args)
    if answer is not None and answer.get("needsApproval"):
        tell_done("needs_auto")
        return
    if answer is None:
        bevo.log("close %s: %s" % (key_for("close", n), why))
    bevo.status("closing")  # the next tick reads the position: gone, or what is left to close


def finish_trade(pos):
    """The trade is no longer open at Ondo: its target, its stop, the time limit, or the owner."""
    opened = bevo.state["opened"]
    done_so_far = trades_done() + 1
    # Every fill since the first open, less what earlier trades already counted: no clock is trusted.
    result = pos.get("realizedSince") or {}
    total = round(num(result.get("realizedPnlUsd")) or 0, 2)
    fees = round(num(result.get("feesUsd")) or 0, 2)
    pnl = round(total - float(bevo.state.get("pnl") or 0), 2)
    fee = round(fees - float(bevo.state.get("fees") or 0), 2)
    bevo.state.update(trades=done_so_far, opened=None, close_pending=None, pnl=total, fees=fees)
    bevo.log("trade %d closed: %s after %s in fees" % (done_so_far, pnl, fee))
    if done_so_far >= MAX_TRADES:
        bevo.state["finished"] = True
        if bevo.state.get("scope") == "main":
            tell_done("closed_main", size=opened["size"], pnl=pnl, fee=fee, trades=done_so_far, total=total)
        else:
            tell_done("closed", size=opened["size"], pnl=pnl, fee=fee, trades=done_so_far, total=total)
        return
    tell("closed_one", trade=done_so_far, pnl=pnl, fee=fee, left=int(MAX_TRADES) - done_so_far)
    bevo.status("waiting_entry" if ENTRY != "now" else "starting")


def watch():
    opened = bevo.state["opened"]
    since = float(bevo.state.get("first_at") or opened["at"]) - 60
    pos, why = ondo("position", "--market", MARKET, "--since", plain(since))
    if pos is None:
        unclear("Ondo position", why)
        return
    bevo.state["unclear"] = 0
    if not pos.get("held"):
        finish_trade(pos)
        return
    if bevo.state.get("close_pending") or (CLOSE_AFTER is not None and time.time() - opened["at"] >= CLOSE_AFTER * 3600):
        send_close(pos)
        return
    pct = pos.get("pnlPctOfMargin") if PCT_OF == "margin" else pos.get("movePct")
    bevo.status("holding", pct=round(num(pct) or 0, 2))


def step():
    if bevo.state.get("finished"):
        return
    problem = settings_problem()
    if problem:
        tell_done("bad_settings", why=problem)
        return
    if bevo.state.get("opened"):
        watch()
        return
    if bevo.state.get("open_pending"):
        check_open()
        return
    if not set_up() or not entry_met():
        return
    try_open()


# Set up at once: an hourly timer's first tick can be an hour after the owner approved.
step()

for tick in bevo.ticks():
    step()
