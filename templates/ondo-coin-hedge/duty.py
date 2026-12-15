"""Hold one coin price-neutral from the duty's own wallet: a short on Ondo Perps and the same
amount of the coin itself in the wallet, so the price cancels out and what is left is the funding
Ondo's shorts receive and Ondo's rewards.

Every tick starts from what the Ondo account and the wallet hold now and moves them toward where
they should be. Nothing is decided from what an earlier command answered, so a lost answer, a
restart or a partial fill is put right by the next read and never by sending something again blind.

  setup   the helper's `ready` signs in and deposits the margin into Ondo; the rest stays in the wallet
  run     Ondo opens the short first and the wallet buys whatever Ondo holds
  close   Ondo closes and the wallet sells the coin back to USDC; the cash stays where it is

It opens only while funding has been paying shorts. While it runs it closes both sides at the loss
limit, at the end date, once the price has risen far enough to take half of the short's margin, or
once funding has run against shorts for FUNDING_CLOSE_DAYS. A fall in the price puts neither side
at risk: the short gains what the coin loses.

Once a side is open the program never ends itself with one still open: an order that was not
signed, a read that failed or a refusal is tried again on the next tick.

Settings: ONDO_SCRIPTS, MARKET, MARGIN_USD, MAX_LOSS_PCT, RUN_DAYS, FUNDING_WARN_DAYS,
FUNDING_CLOSE_DAYS.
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
        "opened": {
            "text": "Hedge open: short {size} {MARKET} on Ondo near ${price} and the same amount of the coin in this duty's wallet · ${position} a side · funding and Ondo's rewards arrive in the Ondo account",
            "push": "Hedge open on Ondo"
        },
        "funding_wait": {
            "text": "Nothing is open yet: shorts have paid {pct}% in funding over the last {hours} hours on Ondo, and this duty opens only once they are being paid · it keeps checking",
            "push": "Waiting to open"
        },
        "funding_warn": {
            "text": "Funding has run against the short for {days} days: about ${paid} paid, {pct}% of the position · it stays open, and closes if that lasts {close_days} days",
            "push": "Funding has turned against the short"
        },
        "funding_warn_open": {
            "text": "Funding has run against the short for {days} days: about ${paid} paid, {pct}% of the position · it stays open until you end it",
            "push": "Funding has turned against the short"
        },
        "daily": {
            "text": "Day {days}: funding received so far ${funding} · the duty holds ${value}, {result} against the start, before the cost of closing"
        },
        "closed_time": {
            "text": "The hedge ran its {RUN_DAYS} days and both sides are closed · the duty holds ${value}, {result} against the start · delete this duty to bring the money home"
        },
        "closed_loss": {
            "text": "Both sides are closed at your {limit}% loss limit · the duty holds ${value}, {result} against the start · delete this duty to bring the money home"
        },
        "closed_rose": {
            "text": "{MARKET} rose far enough from where the hedge opened to take half of the short's margin, so both sides are closed, clear of liquidation · the coin gained what the short lost · the duty holds ${value}, {result} against the start · delete this duty to bring the money home, and file a new one to carry on"
        },
        "closed_funding": {
            "text": "Shorts paid funding over the last {days} days, so both sides are closed · the duty holds ${value}, {result} against the start · delete this duty to bring the money home"
        },
        "closed_unhedged": {
            "text": "The wallet could not buy the coin ({why}), so the Ondo short was closed too · the duty holds ${value}, {result} against the start · delete this duty to bring the money home"
        },
        "closed_gone": {
            "text": "The Ondo short was no longer open, so the coin was sold too · the duty holds ${value}, {result} against the start · delete this duty to bring the money home"
        },
        "open_failed": {
            "text": "Ondo would not take the open · {why} · nothing is open and no coin was bought · delete this duty to bring the money home"
        },
        "ondo_unfunded": {
            "text": "The money did not reach Ondo · {why} · nothing was opened · delete this duty to bring the money home"
        },
        "wallet_short": {
            "text": "The wallet holds ${have} after funding Ondo and the coin needs ${need} · nothing was opened · delete this duty to bring the money home, and file it with a funding card of at least 2.1 times the margin"
        },
        "own_wallet": {
            "text": "This hedge runs only from a wallet of its own that signs by itself, never your main wallet or with a card each step: it could not keep the short and the coin in step · file it again with a new wallet and auto-execute"
        },
        "bad_settings": {
            "text": "This duty cannot run: {why}"
        }
    },
    "ko": {
        "opened": {
            "text": "헤지 진입: Ondo에서 {MARKET} {size} 숏, 가격 약 ${price}, 이 임무의 지갑에는 같은 양의 코인 · 한쪽당 ${position} · 펀딩비와 Ondo 보상은 Ondo 계정으로 들어와요",
            "push": "Ondo에서 헤지 진입"
        },
        "funding_wait": {
            "text": "아직 진입하지 않았어요: 지난 {hours}시간 동안 Ondo에서 숏이 펀딩비로 {pct}%를 냈고, 이 임무는 숏이 펀딩비를 받을 때만 진입해요 · 계속 확인할게요",
            "push": "진입 대기 중"
        },
        "funding_warn": {
            "text": "펀딩비가 {days}일 동안 숏에 불리했어요: 약 ${paid}, 포지션의 {pct}% 지불 · 포지션은 유지하고, {close_days}일 동안 이어지면 종료해요",
            "push": "펀딩비가 숏에 불리해졌어요"
        },
        "funding_warn_open": {
            "text": "펀딩비가 {days}일 동안 숏에 불리했어요: 약 ${paid}, 포지션의 {pct}% 지불 · 직접 종료할 때까지 포지션은 유지해요",
            "push": "펀딩비가 숏에 불리해졌어요"
        },
        "daily": {
            "text": "{days}일째: 지금까지 받은 펀딩비 ${funding} · 임무 보유액 ${value}, 시작 대비 {result}, 종료 비용 반영 전"
        },
        "closed_time": {
            "text": "헤지가 {RUN_DAYS}일 동안 운영되어 양쪽 모두 종료됐어요 · 임무 보유액 ${value}, 시작 대비 {result} · 돈을 돌려받으려면 이 임무를 삭제하세요"
        },
        "closed_loss": {
            "text": "손실 한도 {limit}%에 도달해 양쪽 모두 종료됐어요 · 임무 보유액 ${value}, 시작 대비 {result} · 돈을 돌려받으려면 이 임무를 삭제하세요"
        },
        "closed_rose": {
            "text": "{MARKET} 가격이 헤지 진입 지점에서 크게 올라 숏 증거금의 절반에 이르렀기 때문에, 청산 전에 양쪽 모두 종료했어요 · 숏이 잃은 만큼 코인 가치가 올랐어요 · 임무 보유액 ${value}, 시작 대비 {result} · 돈을 돌려받으려면 이 임무를 삭제하고, 계속하려면 새로 등록하세요"
        },
        "closed_funding": {
            "text": "지난 {days}일 동안 숏이 펀딩비를 내서 양쪽 모두 종료했어요 · 임무 보유액 ${value}, 시작 대비 {result} · 돈을 돌려받으려면 이 임무를 삭제하세요"
        },
        "closed_unhedged": {
            "text": "지갑이 코인을 사지 못해서({why}) Ondo 숏도 종료했어요 · 임무 보유액 ${value}, 시작 대비 {result} · 돈을 돌려받으려면 이 임무를 삭제하세요"
        },
        "closed_gone": {
            "text": "Ondo 숏 포지션이 더 이상 없어서 코인도 팔았어요 · 임무 보유액 ${value}, 시작 대비 {result} · 돈을 돌려받으려면 이 임무를 삭제하세요"
        },
        "open_failed": {
            "text": "Ondo가 진입 주문을 받지 않았어요 · {why} · 열린 포지션도, 산 코인도 없어요 · 돈을 돌려받으려면 이 임무를 삭제하세요"
        },
        "ondo_unfunded": {
            "text": "돈이 Ondo에 도착하지 않았어요 · {why} · 아무것도 열지 않았어요 · 돈을 돌려받으려면 이 임무를 삭제하세요"
        },
        "wallet_short": {
            "text": "Ondo에 입금한 뒤 지갑 잔액은 ${have}이고 코인을 사려면 ${need} 필요해요 · 아무것도 열지 않았어요 · 돈을 돌려받으려면 이 임무를 삭제하고, 증거금의 2.1배 이상을 넣는 자금 카드로 다시 등록하세요"
        },
        "own_wallet": {
            "text": "이 헤지는 스스로 서명하는 전용 지갑에서만 실행돼요. 메인 지갑이나 단계마다 카드를 받는 방식으로는 숏과 코인을 맞춰 유지할 수 없어요 · 새 지갑과 자동 실행으로 다시 등록하세요"
        },
        "bad_settings": {
            "text": "이 임무는 실행할 수 없어요: {why}"
        }
    },
    "zh": {
        "opened": {
            "text": "对冲已开仓：在 Ondo 以约 ${price} 做空 {size} {MARKET}，并在此任务的钱包中持有等量的币 · 每边 ${position} · 资金费和 Ondo 的奖励会进入 Ondo 账户",
            "push": "Ondo 对冲已开仓"
        },
        "funding_wait": {
            "text": "尚未开仓：过去 {hours} 小时内 Ondo 空头支付了 {pct}% 的资金费，此任务只在空头收取资金费时开仓 · 会持续检查",
            "push": "等待开仓"
        },
        "funding_warn": {
            "text": "资金费已连续 {days} 天对空头不利：约支付 ${paid}，占仓位的 {pct}% · 仓位保持不变，若持续 {close_days} 天将平仓",
            "push": "资金费已转为对空头不利"
        },
        "funding_warn_open": {
            "text": "资金费已连续 {days} 天对空头不利：约支付 ${paid}，占仓位的 {pct}% · 仓位会一直保持，直到你结束它",
            "push": "资金费已转为对空头不利"
        },
        "daily": {
            "text": "第 {days} 天：迄今收到资金费 ${funding} · 此任务共有 ${value}，较开始时 {result}，未计平仓成本"
        },
        "closed_time": {
            "text": "对冲已运行 {RUN_DAYS} 天，两边均已平仓 · 此任务共有 ${value}，较开始时 {result} · 删除此任务即可把资金转回"
        },
        "closed_loss": {
            "text": "已在你设定的 {limit}% 亏损上限处平掉两边 · 此任务共有 ${value}，较开始时 {result} · 删除此任务即可把资金转回"
        },
        "closed_rose": {
            "text": "{MARKET} 较开仓时大幅上涨，已吃掉空头一半的保证金，因此在强平前平掉了两边 · 币的涨幅抵消了空头的亏损 · 此任务共有 ${value}，较开始时 {result} · 删除此任务即可把资金转回，如需继续请新建一个"
        },
        "closed_funding": {
            "text": "过去 {days} 天空头一直在支付资金费，因此两边均已平仓 · 此任务共有 ${value}，较开始时 {result} · 删除此任务即可把资金转回"
        },
        "closed_unhedged": {
            "text": "钱包未能买入该币（{why}），因此 Ondo 空头也已平仓 · 此任务共有 ${value}，较开始时 {result} · 删除此任务即可把资金转回"
        },
        "closed_gone": {
            "text": "Ondo 空头已不再持仓，因此币也已卖出 · 此任务共有 ${value}，较开始时 {result} · 删除此任务即可把资金转回"
        },
        "open_failed": {
            "text": "Ondo 未接受开仓 · {why} · 没有持仓，也没有买入币 · 删除此任务即可把资金转回"
        },
        "ondo_unfunded": {
            "text": "资金未到达 Ondo · {why} · 未开任何仓位 · 删除此任务即可把资金转回"
        },
        "wallet_short": {
            "text": "向 Ondo 入金后钱包剩 ${have}，买币需要 ${need} · 未开任何仓位 · 删除此任务即可把资金转回，并用至少为保证金 2.1 倍的资金卡片重新创建"
        },
        "own_wallet": {
            "text": "此对冲只在能自动签名的独立钱包中运行，不用你的主钱包，也不能每一步都弹出卡片：否则无法让空头和币保持同步 · 请用新钱包并开启自动执行重新创建"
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

# The coin held against each market, on Base: cbBTC, and ETH itself.
COINS = {"BTC": "0xcbB7C0000aB88B473b1f5aFd9ef808440eed33Bf:8453", "ETH": "native:8453"}
LEVERAGE = 1             # the short's margin is its whole value: only a doubling liquidates it
DEPOSIT_OVER = 1.05      # Ondo gets the margin plus this, for the bridge and its fees
COIN_OVER = 1.01         # the wallet keeps the position's value plus this for the buy: the swap's fee and slip
FOLLOW_MIN_USD = 15      # a smaller difference between the short and the coin is left alone
UNHEDGED_SHARE = 0.02    # the hedge counts as in place once the coin is within this share of the short
SWAP_MIN_USD = 2         # acp trade swaps nothing smaller, so less coin than this is dust
RISE_LOST = 0.5          # close both once a rise has taken this share of the short's margin
OPEN_FUNDING_HOURS = 72  # it opens only if shorts were paid, on balance, over this long
FUNDING_CHECK_S = 6 * 3600
FUNDING_RETRY_S = 600
FUNDING_WAIT_TELL_S = 86400
FUNDING_MAX_DAYS = 41    # the helper reads 1000 hours of funding at most
COIN_SHOW_S = 600        # how long a swap gets to show in the wallet before the next one may go
REPORT_LOG_S = 3600      # the figures go into Butler's own record of the duty this often
REPORT_NOTE_S = 86400    # and to the owner, quietly, this often
SETUP_WAIT_S = 3 * 3600  # Ondo funded by then, or it ends with nothing opened
SETTLE_WAIT_S = 20
HELPER_TIMEOUT_S = 300
UNCLEAR_LIMIT = 10
OPEN_TRIES = 5           # Ondo opens that filled nothing before it gives up
HEDGE_TRIES = 3          # coin swaps refused in a row before the Ondo side is closed too
UNCLEAR = "no clear answer from the Ondo helper"
NOT_SIGNED = "the duty's wallet did not sign it"
BASE = "8453"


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
COIN = COINS.get(MARKET)
MARGIN = setting("MARGIN_USD")
MAX_LOSS = setting("MAX_LOSS_PCT", 3)
RUN_DAYS = setting("RUN_DAYS")
WARN_DAYS = setting("FUNDING_WARN_DAYS", 14)
CLOSE_DAYS = setting("FUNDING_CLOSE_DAYS", 28)


def settings_problem():
    if not SCRIPTS or not os.path.isfile(HELPER):
        return "the Ondo helper is not at %s" % (HELPER if SCRIPTS else "ONDO_SCRIPTS (empty)")
    if COIN is None:
        return "MARKET is BTC or ETH"
    if MARGIN is None or MARGIN < 50:
        return "MARGIN_USD is at least 50"
    if not 0 < MAX_LOSS < 100:
        return "MAX_LOSS_PCT is between 0 and 100"
    if RUN_DAYS is not None and RUN_DAYS <= 0:
        return "RUN_DAYS is above 0"
    if WARN_DAYS != int(WARN_DAYS) or not 1 <= WARN_DAYS <= FUNDING_MAX_DAYS:
        return "FUNDING_WARN_DAYS is a whole number from 1 to %d" % FUNDING_MAX_DAYS
    if CLOSE_DAYS != int(CLOSE_DAYS) or not 0 <= CLOSE_DAYS <= FUNDING_MAX_DAYS:
        return "FUNDING_CLOSE_DAYS is a whole number from 0 (never) to %d" % FUNDING_MAX_DAYS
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
    got, why = ondo(*args, "--key", "ch:%s:%s:%d" % (bevo.SERVICE_ID, kind, next_step()))
    if got is None:
        bevo.state["ondo_why"] = why[:120]
        bevo.log("Ondo %s: %s" % (kind, why))


def read_ondo():
    """The Ondo account: what it is worth and this market's position (below zero: a short). None
    when it cannot be read: an unreadable account is never taken for an empty one."""
    got, why = ondo("account")
    equity = num((got or {}).get("equityUsd"))
    if equity is None:
        return unclear("Ondo account", why or "not readable")
    size, mark, funding = 0.0, None, None
    for p in got.get("positions") or []:
        if p.get("market") == ONDO_MARKET:
            size, mark, funding = num(p.get("size")), num(p.get("markPrice")), num(p.get("fundingUsd"))
            if size is None or not mark:
                return unclear("Ondo position", "no size or price")
            size = abs(size) if p.get("side") == "long" else -abs(size)
    return {"equity": equity, "size": size, "mark": mark, "funding": funding}


def read_wallet():
    """The duty's own wallet: its USDC and how much of the coin it holds. None when either cannot
    be read: an unreadable wallet is never taken for an empty one."""
    cash, coin = num(bevo.balance().cash_usd), bevo.holding(COIN)
    if cash is None or not coin:
        return unclear("wallet", "not readable")
    return {"cash": cash, "coin": num(coin.amount) or 0.0, "price": num(coin.price_usd),
            "token": coin.trade_token, "chain": coin.trade_chain}


def settle(wait=0):
    """Ask what became of the coin swaps. True once none is still out: until then nothing more is
    sent, since a read of the wallet may not show them yet."""
    for done in bevo.orders.settle(wait=wait):
        if done.fate == "bought":
            bevo.state["coin_fails"] = 0
        elif done.fate in ("refused", "dropped"):
            # Nothing moved, so there is nothing for the wallet to show.
            bevo.state.update(coin_fails=int(bevo.state.get("coin_fails") or 0) + 1,
                              coin_why=str(done.reason or done.fate)[:120], coin_sent=None)
            bevo.log("coin swap %s %s: %s" % (done.ref, done.fate, done.reason))
    out = bevo.orders.open
    return not (out.placed or out.queued)


def swap_showing(wallet):
    """False while the last swap sent has not reached the wallet's balances: acting on a wallet
    that shows half of it would buy twice, or count the dollars spent as lost."""
    sent = bevo.state.get("coin_sent")
    if not sent:
        return True
    moved = abs(wallet["coin"] - sent["coin"]) > 1e-12 and abs(wallet["cash"] - sent["cash"]) > 0.5
    if moved or time.time() - sent["at"] > COIN_SHOW_S:
        bevo.state["coin_sent"] = None
        return True
    return False


def trade_ondo(kind, *args):
    """Send Ondo one order that fills now or not at all, then read the account again: what it holds
    afterwards is the answer, whatever the command said."""
    send_ondo(kind, *args)
    return read_ondo()


def follow(short, wallet, mark):
    """Make the wallet hold as much of the coin as Ondo is short. The only place the coin is traded."""
    gap = short - wallet["coin"]
    usd = abs(gap) * mark
    if usd < (FOLLOW_MIN_USD if short else SWAP_MIN_USD):
        return
    if gap > 0:
        spend = math.floor(min(usd, wallet["cash"]) * 100) / 100
        if spend < SWAP_MIN_USD:
            # Out of USDC. A sliver left unbought is left alone; a real share of the hedge is not.
            if usd >= UNHEDGED_SHARE * short * mark:
                bevo.state.update(coin_fails=int(bevo.state.get("coin_fails") or 0) + 1,
                                  coin_why="the wallet has no USDC left to buy the coin")
            return
        token, chain = bevo.pin(COIN)
        # From Base by name: left to choose, the route could take USDC on its way to Ondo.
        argv = ["acp", "trade", "--token-in", "usdc", "--amount-in", plain(spend), "--chain-in", BASE,
                "--token-out", token, "--chain-out", chain]
    else:
        amount = math.floor(min(-gap, wallet["coin"]) * 1e8) / 1e8
        if amount <= 0:
            return
        argv = ["acp", "trade", "--token-in", wallet["token"], "--chain-in", wallet["chain"],
                "--amount-in", plain(amount), "--token-out", "usdc", "--chain-out", BASE]
    bevo.state["coin_sent"] = {"coin": wallet["coin"], "cash": wallet["cash"], "at": time.time()}
    bevo.orders.place("coin:%d" % next_step(), argv)
    settle(SETTLE_WAIT_S)


def set_up():
    """True once Ondo holds the margin and the wallet the dollars for the coin. Nothing is open
    yet, so this is the one phase that may end the duty."""
    state = bevo.state
    if not state.get("setup_at"):
        state["setup_at"] = time.time()
    late = time.time() - state["setup_at"] > SETUP_WAIT_S
    deposit = plain(round(MARGIN * DEPOSIT_OVER, 2))
    # The open's fee comes out of the same balance as its margin.
    need = plain(math.ceil(MARGIN * 1.002 * 100) / 100)
    got, why = ondo("ready", "--need", need, "--deposit", deposit, "--key", "ch:%s:setup" % bevo.SERVICE_ID,
                    "--accept-terms")
    if got is None:
        if why == NOT_SIGNED:
            tell_done("own_wallet")
        if why == UNCLEAR:
            unclear("Ondo setup", why)
        else:
            bevo.fail("Ondo setup: %s" % why)
        return False
    if got.get("walletScope") == "main":
        tell_done("own_wallet")
    ready = got.get("status")
    if ready == "deposit_card" or bevo.orders.open.approval:
        tell_done("own_wallet")  # a card is with the owner: this wallet does not sign by itself
    if ready in ("deposit_failed", "short") or (late and ready != "ready"):
        tell_done("ondo_unfunded", why=got.get("why") or "Ondo had not credited the deposit in time")
    if ready == "ready":
        wallet = read_wallet()
        if wallet is None:
            return False
        if wallet["cash"] < MARGIN * COIN_OVER:
            tell_done("wallet_short", have=round(wallet["cash"], 2), need=round(MARGIN * COIN_OVER, 2))
        return True
    state["unclear"] = 0
    bevo.status("funding")
    return False


def funding_pct(hours):
    """What funding added up to over that many hours, as a percent of a position: above zero,
    shorts were paid. None when it cannot be read."""
    got, why = ondo("funding", "--market", MARKET, "--hours", str(int(hours)))
    pct = num((got or {}).get("sumPct"))
    if pct is None:
        bevo.log("Ondo funding: %s" % (why or "no figure"))
    return pct


def may_open():
    """True once shorts have been paid, on balance, over the last OPEN_FUNDING_HOURS. A short
    opened while they are paying starts by losing what it is here to collect."""
    state, now = bevo.state, time.time()
    if now < (state.get("funding_next") or 0):
        bevo.status("waiting")
        return False
    pct = funding_pct(OPEN_FUNDING_HOURS)
    if pct is not None and pct >= 0:
        return True
    state["funding_next"] = now + FUNDING_RETRY_S
    if pct is not None:
        since = state.setdefault("wait_since", now)
        if now - since >= FUNDING_WAIT_TELL_S and not state.get("wait_told"):
            state["wait_told"] = True
            tell("funding_wait", pct=round(-pct, 4), hours=OPEN_FUNDING_HOURS)
    bevo.status("waiting")
    return False


def funding_turned(mark):
    """True once funding has run against shorts for FUNDING_CLOSE_DAYS; before that, the owner is
    told once it has for FUNDING_WARN_DAYS. Read a few times a day: a single hour says nothing."""
    state, now = bevo.state, time.time()
    if now < (state.get("funding_next") or 0):
        return False
    state["funding_next"] = now + FUNDING_CHECK_S
    held_days = (now - state["opened"]) / 86400
    for days, closes in ((CLOSE_DAYS, True), (WARN_DAYS, False)):
        if not days or held_days < days:
            continue
        pct = funding_pct(days * 24)
        if pct is None:
            state["funding_next"] = now + FUNDING_RETRY_S
            return False
        if pct < 0 and closes:
            return True
        if pct < 0 and not state.get("warned"):
            state["warned"] = True
            paid = round(-pct / 100 * state["size"] * mark, 2)
            if CLOSE_DAYS:
                tell("funding_warn", days=int(days), pct=round(-pct, 4), paid=paid, close_days=int(CLOSE_DAYS))
            else:
                tell("funding_warn_open", days=int(days), pct=round(-pct, 4), paid=paid)
        elif pct >= 0 and not closes:
            state["warned"] = False
    return False


def open_ondo():
    """The Ondo short, opened at the market inside the helper's price bound. Returns the account
    as it then stands, or None when it could not be read or nothing filled."""
    now = trade_ondo("open", "open", "--market", MARKET, "--side", "short", "--margin", plain(MARGIN),
                     "--leverage", str(LEVERAGE))
    if now is None or now["size"] < 0:
        return now
    tries = int(bevo.state.get("open_tries") or 0) + 1
    bevo.state["open_tries"] = tries
    if tries >= OPEN_TRIES:
        tell_done("open_failed", why=bevo.state.get("ondo_why") or "nothing filled inside the price bound")
    bevo.status("opening")
    return None


def price(now, wallet):
    """The coin's price: Ondo's own while the short is open, so both sides are counted at one
    price, else the wallet's, else the last one seen. None when there has never been one."""
    found = now["mark"] or wallet["price"] or bevo.state.get("price")
    if found:
        bevo.state["price"] = found
    return found


def worth(now, wallet):
    """Everything the duty holds, in dollars: the Ondo account, the wallet's USDC and the coin."""
    return now["equity"] + wallet["cash"] + wallet["coin"] * (price(now, wallet) or 0)


def dollars(value):
    """Cents, and four places under a dollar: an hour of funding on a small position is under a cent."""
    return round(value, 2 if abs(value) >= 1 else 4)


def show_holding():
    shown = bevo.state.get("shown") or {}
    bevo.status("holding", funding=shown.get("funding"), result=shown.get("result"))


def report(now, wallet, short):
    """What the hedge has made so far: under the duty's title on every check, in Butler's own
    record of the duty each hour, which is what it answers "how is it doing" from, and to the
    owner once a day. The result is against what the duty held before it opened, so it carries
    the cost of opening and not yet the cost of closing."""
    state, at = bevo.state, time.time()
    value = round(worth(now, wallet), 2)
    result = round(value - state["base"], 2)
    funding = None if now["funding"] is None else dollars(now["funding"])
    state["shown"] = {"funding": funding, "result": result}
    show_holding()
    if at - (state.get("logged") or 0) >= REPORT_LOG_S:
        state["logged"] = at
        bevo.log("holding: short %s %s on Ondo and %s in the wallet · funding received since it opened: %s · "
                 "the duty holds $%s, $%s against the $%s it started with, before the cost of closing" %
                 (plain(short), MARKET, plain(wallet["coin"]),
                  "not readable" if funding is None else "$%s" % funding, value, result, state["base"]))
    if funding is not None and at - (state.get("noted") or state["opened"]) >= REPORT_NOTE_S:
        state["noted"] = at
        tell("daily", quiet=True, days=int((at - state["opened"]) // 86400), funding=funding,
                    value=value, result=result)


def run(now, wallet):
    state = bevo.state
    if state.get("base") is None:
        # What the duty holds before anything opens: every fee and funding payment after this
        # shows up as a change in it, which is what the loss limit measures.
        state["base"] = round(worth(now, wallet), 2)
    short = -now["size"]
    if state.get("size") is None:
        if short <= 0:
            if not may_open():
                return
            now = open_ondo()
            if now is None:
                return
            short = -now["size"]
        # What Ondo filled is the hedge's size, and its price is where a rise is measured from.
        state.update(size=short, entry=now["mark"], opened=time.time(), funding_next=0)
    size = state["size"]

    why = None
    if short <= 0:
        why = "gone"
    elif RUN_DAYS is not None and time.time() - state["opened"] >= RUN_DAYS * 86400:
        why = "time"
    elif state["base"] - worth(now, wallet) >= state["base"] * MAX_LOSS / 100:
        why = "loss"
    elif int(state.get("coin_fails") or 0) >= HEDGE_TRIES:
        why = "unhedged"
    elif (now["mark"] / state["entry"] - 1) * LEVERAGE >= RISE_LOST:
        why = "rose"
    elif funding_turned(now["mark"]):
        why = "funding"
    if why:
        state.update(phase="close", why=why)
        close(now, wallet)
        return

    follow(short, wallet, now["mark"])
    if not state.get("told") and abs(short - wallet["coin"]) < max(FOLLOW_MIN_USD / now["mark"], UNHEDGED_SHARE * size):
        state["told"] = True  # said once the wallet is seen holding the coin
        value = round(size * state["entry"], 2)
        tell("opened", size=size, price=state["entry"], position=value)
    report(now, wallet, short)


def close(now, wallet):
    state = bevo.state
    if now["size"]:
        now = trade_ondo("close", "close", "--market", MARKET)
        if now is None:
            return
    at = price(now, wallet)
    if wallet["coin"] and not at:
        return unclear("coin", "no price to sell it at")
    left = wallet["coin"] * (at or 0)
    if not now["size"] and left < SWAP_MIN_USD:
        finish(round(now["equity"] + wallet["cash"] + left, 2))
    follow(-now["size"], wallet, at or 0)
    checks = int(state.get("closing") or 0) + 1
    state["closing"] = checks
    if checks % UNCLEAR_LIMIT == 0:
        bevo.fail("still closing after %d checks: Ondo holds %s and the wallet %s %s" %
                  (checks, plain(now["size"]), plain(wallet["coin"]), MARKET))
    bevo.status("closing")


def finish(value):
    """Both sides are flat. The cash stays in the Ondo account and the wallet: deleting the duty
    brings it home."""
    why, result = bevo.state.get("why"), round(value - bevo.state["base"], 2)
    bevo.state["phase"] = "done"
    if why == "time":
        tell_done("closed_time", value=value, result=result)
    elif why == "loss":
        tell_done("closed_loss", value=value, result=result, limit=MAX_LOSS)
    elif why == "rose":
        tell_done("closed_rose", value=value, result=result)
    elif why == "funding":
        tell_done("closed_funding", value=value, result=result, days=int(CLOSE_DAYS))
    elif why == "unhedged":
        tell_done("closed_unhedged", value=value, result=result, why=bevo.state.get("coin_why") or "it was refused")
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
        unclear("coin swap", "still out")
        return
    now = read_ondo()
    wallet = read_wallet() if now is not None else None
    if wallet is None:
        return
    bevo.state["unclear"] = 0
    if not swap_showing(wallet):
        if phase == "close":
            bevo.status("closing")
        else:
            show_holding()
        return
    if phase == "run":
        run(now, wallet)
    else:
        close(now, wallet)


# Set up at once: the first tick can be a minute after the owner approved.
step()

for tick in bevo.ticks():
    step()
