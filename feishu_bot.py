# -*- coding: utf-8 -*-
"""飞书互动机器人：发「收益率计算」→ 回提示 → 按格式发股票+日期 → 回测算结果。

依赖：
    pip install lark-oapi
环境变量（用户级即可，别写进代码）：
    FEISHU_APP_ID / FEISHU_APP_SECRET
运行：
    python feishu_bot.py            # 长连接常驻，无需公网 IP、无需内网穿透
    python feishu_bot.py --selftest # 只测解析逻辑，不联网
    python feishu_bot.py --once "章源钨业 2026-11-20 2026-12-18"   # 本地模拟一条消息
"""
import os, sys, re, json, datetime as dt, sqlite3

import calc_return
from model import DB

APP_ID = os.getenv("FEISHU_APP_ID", "").strip()
APP_SECRET = os.getenv("FEISHU_APP_SECRET", "").strip()

HELP = """钨价助手 · 收益率计算

请按这个格式回我一条：
股票 买入日期 卖出日期
例如：章源钨业 2026-11-20 2026-12-18

· 股票可写：章源钨业 / 002378 / 中钨高新 / 000657 / 全部（两只都算）
· 日期用 2026-11-20，也可写 2026/11/20、20261120
· 价格按日线收盘价：买入日非交易日取其后首个交易日，卖出日非交易日取其前最近交易日
· 想看格式说明，随时再发「收益率计算」"""


# ---------- 文本解析 ----------
ALIASES = {
    "002378": "002378", "sz002378": "002378",
    "000657": "000657", "sz000657": "000657",
    "章源": "002378", "章源钨业": "002378", "章源鎢業": "002378",
    "中钨": "000657", "中钨高新": "000657", "中鎢": "000657",
    "all": "all", "全部": "all", "两只": "all", "都算": "all",
}
TRIGGERS = ("收益率计算", "收益率", "收益计算", "算收益", "测算收益", "帮我算收益")


def norm(text):
    """全角转半角、去 @ 提及、压缩空白。"""
    s = text or ""
    s = re.sub(r"@_user_\d+|@\S+\s*", " ", s)          # 去掉 @机器人 占位
    out = []
    for ch in s:
        code = ord(ch)
        if code == 0x3000:
            out.append(" ")
        elif 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        else:
            out.append(ch)
    return re.sub(r"\s+", " ", "".join(out)).strip()


def parse_date(tok):
    """支持 2026-11-20 / 2026/11/20 / 20261120 / 11-20（补当年）。"""
    t = tok.strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y%m%d"):
        try:
            return dt.datetime.strptime(t, fmt).date().isoformat()
        except ValueError:
            pass
    m = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})", t)
    if m:
        return dt.date(dt.date.today().year, int(m.group(1)), int(m.group(2))).isoformat()
    return None


def parse_query(text):
    """返回 ('help', None) / ('calc', (code, buy, sell)) / (None, None)。"""
    s = norm(text)
    if not s:
        return None, None
    for kw in TRIGGERS:
        if kw in s.replace(" ", ""):
            # 「收益率计算 002378 2026-11-20 2026-12-18」这种一次说完也算
            rest = s.replace(kw, " ")
            hit = _extract(rest)
            return ("calc", hit) if hit else ("help", None)
    hit = _extract(s)
    return ("calc", hit) if hit else (None, None)


def _extract(s):
    """从带空格的文本里抽两个日期 + 股票别名（不能先去掉空格，否则代码数字会黏到年份上）。"""
    dates = re.findall(r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{8}|\d{1,2}[-/.]\d{1,2}", s)
    if len(dates) < 2:
        return None
    buy, sell = parse_date(dates[0]), parse_date(dates[1])
    if not buy or not sell:
        return None
    flat = s.replace(" ", "")
    code = None
    for alias in sorted(ALIASES, key=len, reverse=True):
        if alias in flat:
            code = ALIASES[alias]
            break
    if not code:
        return None
    return code, buy, sell


# ---------- 渲染 ----------
def data_range():
    try:
        con = sqlite3.connect(DB)
        row = con.execute("SELECT MIN(d), MAX(d) FROM stock_daily").fetchone()
        con.close()
        return row if row and row[0] else (None, None)
    except Exception:
        return (None, None)


def render(results):
    """把 calc_return.calc 的结果列表渲染成飞书文本。"""
    if not results:
        return "没查到数据。请检查股票代码和日期是否在日线范围内。"
    blocks = []
    for r in results:
        lines = [f"【{r['name']} {r['code']}】"]
        if r["buy_d"] != r["buy_day_req"]:
            if r["buy_day_req"] < r["first"]:
                lines.append(f"买入日早于数据起点 {r['first']}，按 {r['buy_d']} 计算")
            else:
                lines.append(f"买入日非交易，顺延至 {r['buy_d']}")
        if r["sell_d"] != r["sell_day_req"]:
            if r["sell_day_req"] > r["last"]:
                lines.append(f"卖出日晚于最新数据 {r['last']}，按 {r['sell_d']} 计算")
            else:
                lines.append(f"卖出日非交易，前移至 {r['sell_d']}")
        lines.append(f"买入 {r['buy_d']} 收盘 {r['buy_px']:.2f}")
        lines.append(f"卖出 {r['sell_d']} 收盘 {r['sell_px']:.2f}")
        word = "收益率" if r["ret"] >= 0 else "损失率"
        tail = (f"，年化 {r['annual']:+.1%}"
                if (r["annual"] is not None and r["days"] >= 30) else "")
        lines.append(f"{word} {r['ret']:+.2%}（持有 {r['hold_bars']} 个交易日 / "
                     f"{r['days']} 自然日{tail}）")
        lines.append(f"期间最高 {r['high']:.2f}　最低 {r['low']:.2f}　"
                     f"最大回撤 {r['mdd']:.2%}")
        band = f"{r['lo']:.2f}–{r['hi']:.2f}"
        if r["premium"] <= 1e-9:
            band += "（当日无政策溢价，收缩为单点）"
        lines.append(f"买入日模型区间 {band}　中值 {r['mid']:.2f}")
        lines.append(f"卖出价{'落在' if r['inside'] else '未落在'}该区间内，"
                     f"相对中值 {r['gap']:+.1%}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n\n以上为规则计算，不构成投资建议。"


def compute(code, buy, sell):
    con = sqlite3.connect(DB)
    codes = [code] if code != "all" else list(calc_return.NAMES)
    out = []
    for c in codes:
        try:
            r = calc_return.calc(con, c, buy, sell)
        except Exception:
            r = None
        if r:
            out.append(r)
    con.close()
    return out


def handle(text):
    """核心分发：给一段用户文本，返回要回复的文本。"""
    kind, payload = parse_query(text)
    if kind == "help":
        a, b = data_range()
        tip = f"\n\n当前日线范围：{a} ~ {b}" if a else ""
        return HELP + tip
    if kind == "calc":
        code, buy, sell = payload
        res = compute(code, buy, sell)
        if not res:
            a, b = data_range()
            return (f"没算出来：日期不在日线范围（{a} ~ {b}）内，或卖出日早于买入日。\n"
                    f"再发「收益率计算」看格式。")
        return render(res)
    return ""


# ---------- 飞书长连接 ----------
def run_bot():
    try:
        import lark_oapi as lark
        from lark_oapi.api.im.v1 import (CreateMessageRequest, CreateMessageRequestBody,
                                         P2ImMessageReceiveV1)
        # 兼容补丁：SDK 1.9.0 的 token/接口请求不带 Content-Type，飞书端按非法参数返回 10003，
        # 这里在有请求体时补上 application/json。
        from lark_oapi.core.http import transport as _transport
        _orig_build_header = _transport._build_header

        def _build_header_json(request, option, conf=None):
            headers = _orig_build_header(request, option, conf)
            if getattr(request, "body", None) is not None:
                headers.setdefault("Content-Type", "application/json; charset=utf-8")
            return headers

        _transport._build_header = _build_header_json
    except ImportError:
        print("缺少依赖：pip install lark-oapi")
        sys.exit(1)
    if not (APP_ID and APP_SECRET):
        print("请先设置环境变量 FEISHU_APP_ID / FEISHU_APP_SECRET")
        sys.exit(1)

    client = lark.Client.builder().app_id(APP_ID).app_secret(APP_SECRET).build()
    seen = set()

    def reply(chat_id, text):
        body = (CreateMessageRequestBody.builder()
                .receive_id(chat_id).msg_type("text")
                .content(json.dumps({"text": text}, ensure_ascii=False)).build())
        req = (CreateMessageRequest.builder().receive_id_type("chat_id")
               .request_body(body).build())
        resp = client.im.v1.message.create(req)
        if not resp.success():
            print("[回复失败]", resp.code, resp.msg)

    def on_message(data: P2ImMessageReceiveV1):
        try:
            ev = data.event
            msg = ev.message
            if msg.message_id in seen:          # 飞书会重推，去重
                return
            seen.add(msg.message_id)
            if len(seen) > 500:
                seen.clear()
            if msg.message_type != "text":
                return
            text = json.loads(msg.content).get("text", "")
            print(f"[收到] {text[:60]}")
            out = handle(text)
            if out:
                reply(msg.chat_id, out)
                print("[已回复]", len(out), "字")
        except Exception as e:
            print("[处理异常]", type(e).__name__, e)

    handler = (lark.EventDispatcherHandler.builder("", "")
               .register_p2_im_message_receive_v1(on_message).build())
    # 每日日跑 + 前瞻影子记录（15:55，周一至周五）。失败不影响机器人收消息。
    try:
        import shadow_live
        shadow_live.start_scheduler(15, 55)
        print("[shadow] 每日 15:55 定时记录已启动")
    except Exception as e:
        print("[shadow] 调度未启动:", type(e).__name__, e)

    print("钨价助手已上线（长连接）。在飞书里发「收益率计算」试试。Ctrl+C 退出。")
    lark.ws.Client(APP_ID, APP_SECRET, event_handler=handler,
                   log_level=lark.LogLevel.INFO).start()


# ---------- 自检 ----------
def selftest():
    cases = [
        ("收益率计算", "help"),
        ("收益计算", "help"),
        ("章源钨业 2026-11-20 2026-12-18", "calc"),
        ("002378 2026-11-20 2026-12-18", "calc"),
        ("中钨 2026/11/20 2026/12/18", "calc"),
        ("全部 20261120 20261218", "calc"),
        ("收益率计算 002378 2026-11-20 2026-12-18", "calc"),
        ("@_user_1 章源 11-20 12-18", "calc"),
        ("你好", None),
        ("002378 2026-11-20", None),
    ]
    bad = 0
    for text, want in cases:
        kind, payload = parse_query(text)
        ok = kind == want
        bad += 0 if ok else 1
        print(("✅" if ok else "❌"), repr(text), "→", kind, payload or "")
    print("\n解析自检：", "全部通过" if not bad else f"{bad} 条不符合预期")
    print("\n示例回复：\n" + handle("章源钨业 2026-11-20 2026-12-18"))


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    elif "--once" in sys.argv:
        i = sys.argv.index("--once")
        print(handle(sys.argv[i + 1] if i + 1 < len(sys.argv) else ""))
    else:
        run_bot()
