# -*- coding: utf-8 -*-
"""一键：抓价格 → 抓新闻 → 生成看板 → 推送飞书（卡片 + 人话版）。"""
import os, sys, datetime as dt, requests
from pathlib import Path
import fetch_price, fetch_news, fetch_policy, fetch_stock, model, dashboard, backtest
import fetch_dividend

LOG = Path(__file__).with_name("last_run.log")

class Tee:
    """同时写屏幕和 last_run.log（UTF-8，每次覆盖）。"""
    def __init__(self, fp): self.fp = fp
    def write(self, s):
        sys.__stdout__.write(s); self.fp.write(s)
    def flush(self):
        if not sys.__stdout__.closed: sys.__stdout__.flush()
        if not self.fp.closed: self.fp.flush()

WEBHOOK = os.getenv("FEISHU_WEBHOOK", "").strip()      # 飞书群机器人地址
THRESHOLD = float(os.getenv("GAP_THRESHOLD", "0.03"))  # 价差率告警阈值
BT_H = model.CONF["horizon"]  # 回测主推窗口 = 弹性区间参考有效期（交易日）
BT_NAMES = [("002378", "章源钨业"), ("000657", "中钨高新")]

def send(payload):
    """发一条消息（卡片或文本）。未配置 webhook 时只在日志里跳过。"""
    if not WEBHOOK:
        print("[跳过推送] 未设置 FEISHU_WEBHOOK")
        return
    r = requests.post(WEBHOOK, json=payload, timeout=10)
    try:
        print("[推送]", r.status_code, r.json().get("code"))
    except Exception:
        print("[推送]", r.status_code, r.text[:80])

# 行情字段：品种键 → 看板标签 → 单位
PRICE_ROWS = [
    ("钨精矿55%", "55%精矿", "万/标吨"),
    ("APT", "APT", "万/吨"),
    ("钨粉", "钨粉", "万/吨"),
    ("碳化钨粉", "碳化钨粉", "万/吨"),
    ("70钨铁", "70钨铁", "万/吨"),
]

def _fmt_bt(a):
    if not a:
        return "样本 0"
    return (f"命中 {a['inside']}/{a['n']}（{a['hit_pct']:.0%}），"
            f"方向 {a['dir_ok']}/{a['n']}（{a['dir_pct']:.0%}），"
            f"价格准确 {a['acc_tol']}/{a['n']}（±3%，{a['acc_tol_pct']:.0%}），"
            f"偏差 {a['mae']:.1%}")

def bt_card_lines(bt):
    lines = [f"**区间回测**（{BT_H} 交易日 · 政策日子样本）"]
    for code, name in BT_NAMES:
        r = (bt.get(code) or {}).get(BT_H)
        if not r or not r["n_active"]:
            lines.append(f"**{name}**：政策日样本不足")
            continue
        a = r["agg"]
        lines.append(
            f"**{name}** 政策日 {r['n_active']} 个：{_fmt_bt(a)}")
    return "\n".join(lines)

def bt_plain(bt):
    parts = []
    for code, name in BT_NAMES:
        r = (bt.get(code) or {}).get(BT_H)
        if not r or not r["n_active"]:
            parts.append(f"{name}政策日样本不足")
            continue
        a = r["agg"]
        parts.append(
            f"{name}方向 {a['dir_ok']}/{a['n']}，价格准确 {a['acc_tol']}/{a['n']}（±3%）")
    if not parts:
        return ""
    return (f"回测（{BT_H} 个交易日政策日样本）：" + "，".join(parts) +
            "；样本偏少，仅供参考。")

def build_concise(m, bt):
    """精简版推送：昨收 · 10 日预测中值 · 价格准确率。"""
    lines = [f"钨价监测 · 精简版（参考有效期 {BT_H} 个交易日）"]
    for s in m["stocks"]:
        r = (bt.get(s["code"]) or {}).get(BT_H)
        a = (r or {}).get("agg")
        prev = s.get("prev") or s["price"]
        if a:
            acc = f"价格准确 {a['acc_tol']}/{a['n']}（{a['acc_tol_pct']:.0%}）"
        else:
            acc = "样本不足"
        lines.append(
            f"{s['name']} 昨收 {prev:.2f}｜{BT_H}日预测中值 {s['mid']:.2f}｜{acc}")
    return "\n".join(lines)

def build_card(day, d, long_, gap, fresh, m, warn, bt=None):
    fields = []
    for key, label, unit in PRICE_ROWS:
        if key not in d:
            continue
        lo, hi, mid, _u = d[key]
        fields.append({"is_short": True, "text": {"tag": "lark_md",
            "content": f"**{label}**\n{lo:g}–{hi:g}（中值 {mid:g}，{unit}）"}})

    elements = [{"tag": "div", "fields": fields}]

    gap_txt = f"**长单价** {long_:g} 万/标吨　**价差率** {gap:+.1%}"
    if warn:
        gap_txt += "\n<font color='red'>⚠️ 报价强于成交，趋势待确认（价差 > 阈值）</font>"
    elements.append({"tag": "div", "text": {"tag": "lark_md", "content": gap_txt}})

    n1, n2 = m.get("n1", 0), m.get("n2", 0)
    elements.append({"tag": "div", "text": {"tag": "lark_md",
        "content": f"**政策溢价** {m['premium']-1:+.1%}（一级 {n1} 条 / 二级 {n2} 条）"
                   f"　**钨价动量** {m['tung_ret']:+.1%}　**有效钨价** {m['eff_price']:g} 万/标吨"}})

    if m["stocks"]:
        st = "\n".join(
            f"**{s['name']}** {s['code']}　现价 {s['price']:.2f}　弹性区间 {s['lo']:.2f}–{s['hi']:.2f}"
            for s in m["stocks"])
        st += f"\n<font color='gray'>参考有效期：{BT_H} 个交易日（区间每日重算）</font>"
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": st}})

    if bt:
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": bt_card_lines(bt)}})

    if fresh:
        elements.append({"tag": "div", "text": {"tag": "lark_md",
            "content": "🚨 **新增钨相关政策**：" + "；".join(fresh[:3])}})

    elements.append({"tag": "note", "elements": [{"tag": "plain_text",
        "content": "规则计算记录，不构成投资建议"}]})

    return {"msg_type": "interactive", "card": {
        "header": {"title": {"tag": "plain_text", "content": f"钨价日报 {day}"},
                   "template": "red" if warn else "blue"},
        "elements": elements}}

def build_plain(d, spot, long_, gap, fresh, m, bt=None):
    """人话版：把规则和数字翻译成日常表述。"""
    parts = [f"今天钨原料现货中值 {spot:g} 万/标吨。"]
    if long_:
        diff = f"高出 {gap:.1%}" if gap >= 0 else f"低于 {abs(gap):.1%}"
        parts.append(f"上游协议价 {long_:g} 万，比现货{diff}，"
                     "卖方报价偏强、成交一般，暂时看不出方向。")
    if m["stocks"]:
        parts.append("按政策与钨价动量折算（参考 " + str(BT_H) + " 个交易日）：" + "；".join(
            f"{s['name']}现价 {s['price']:.2f}，弹性区间 {s['lo']:.2f}–{s['hi']:.2f}"
            for s in m["stocks"]) + "。")
    parts.append(f"政策折算利好 {(m['premium']-1):.1%}，钨价近 10 日动量 {m['tung_ret']:+.1%}，参考钨价 {m['eff_price']:g} 万。")
    if bt:
        bt_txt = bt_plain(bt)
        if bt_txt:
            parts.append(bt_txt)
    if fresh:
        parts.append("另有新政策：" + "；".join(fresh[:3]) + "。")
    parts.append("以上为既定规则计算，不构成投资建议。")
    return "".join(parts)

def main():
    # 1) 价格
    try:
        d = fetch_price.parse(fetch_price.fetch_text())
        con = fetch_price.init(); fetch_price.save(d, con=con); con.close()
        print("价格 OK", len(d), "项")
        if "长单55%黑钨精矿" not in d:      # 长单价不是每天都有，缺了会让价差卡片消失
            print("  ⚠ 今日未抓到长单价，看板沿用最近一次报价；"
                  "可手工录入：python fetch_price.py --long 40.5")
    except Exception as e:
        print("价格失败:", type(e).__name__, e); d = {}

    # 1.5) 历史价格自愈：仓库里只有几十天行情时（换机器、数据库被重置），
    #      动量和回测都需要长历史，这里自动补一次，失败不影响主流程。
    try:
        _con = fetch_price.init()
        _n = _con.execute(
            "SELECT COUNT(*) FROM price WHERE item IN ('钨精矿55%','黑钨精矿65%')").fetchone()[0]
        _con.close()
        if _n < 80:
            print(f"历史价格仅 {_n} 条，触发历史回补（backfill_tungsten）…")
            import backfill_tungsten
            backfill_tungsten.main()
        else:
            print("历史价格", _n, "条，无需回补")
    except Exception as e:
        print("历史回补跳过:", type(e).__name__, e)

    # 2) 新闻
    try:
        con = fetch_news.init(); total = 0
        for p in fetch_news.PAGES:
            total += fetch_news.save(fetch_news.parse(fetch_news.fetch(fetch_news.BASE + p)), con=con)
        con.close(); print("新闻 OK", total, "条")
    except Exception as e:
        print("新闻失败:", type(e).__name__, e)

    # 2.5) 政策公告
    fresh = []
    try:
        n_pol, fresh = fetch_policy.collect()
        print("政策 OK", n_pol, "条；新增一级政策", len(fresh))
    except Exception as e:
        print("政策失败:", type(e).__name__, e)

    # 2.5) 股价日线
    try:
        print("股价", fetch_stock.collect(), "条")
    except Exception as e:
        print("股价失败:", type(e).__name__, e)

    # 2.55) 分红（银行股息率用；一年最多变两次，抓失败不影响主流程）
    try:
        print("分红", fetch_dividend.collect(), "条")
    except Exception as e:
        print("分红失败:", type(e).__name__, e)

    # 2.6) 政策联动估值
    m = {"stocks": [], "premium": 1.0, "eff_price": 0, "n1": 0, "n2": 0}
    try:
        m = model.compute()
        print(f"估值 OK 溢价{m['premium']-1:+.1%} 有效钨价{m['eff_price']}万")
    except Exception as e:
        print("估值失败:", type(e).__name__, e)

    # 2.7) 弹性区间回测（历史区间 vs 未来实际收盘）
    bt = {}
    try:
        bt = backtest.summary()
        print("回测 OK")
    except Exception as e:
        print("回测失败:", type(e).__name__, e)

    # 2.8) 前瞻影子测试：同日记录「含政策 C」与「去政策 A」，到期结算
    try:
        import shadow_live
        print("影子日志", shadow_live.log_today(), "条")
    except Exception as e:
        print("影子日志失败:", type(e).__name__, e)

    # 2.9) 银行方向倾向：记今日一条（同日覆盖），20 个交易日后可结算
    try:
        import bank_direction
        print("银行方向日志", bank_direction.log_today(), "条")
    except Exception as e:
        print("银行方向日志失败:", type(e).__name__, e)

    # 3) 看板
    print("看板:", dashboard.build())

    # 4) 推送：卡片 + 人话版
    spot = d.get("钨精矿55%", (0, 0, 0, "", ""))[2]
    long_ = d.get("长单55%黑钨精矿", (0, 0, 0, "", ""))[2]
    if not long_:
        con0 = fetch_price.init()
        row = con0.execute("""SELECT mid FROM price WHERE item='长单55%黑钨精矿'
                              ORDER BY d DESC LIMIT 1""").fetchone()
        con0.close()
        long_ = row[0] if row else 0

    if spot and long_:
        gap = (long_ - spot) / spot
        warn = abs(gap) >= THRESHOLD
        day = dt.date.today().isoformat()
        send(build_card(day, d, long_, gap, fresh, m, warn, bt))
        send({"msg_type": "text",
              "content": {"text": build_plain(d, spot, long_, gap, fresh, m, bt)}})
        send({"msg_type": "text",
              "content": {"text": build_concise(m, bt)}})
    print("完成")

if __name__ == "__main__":
    with LOG.open("w", encoding="utf-8") as f:
        f.write(f"=== {dt.datetime.now():%Y-%m-%d %H:%M:%S} ===\n")
        sys.stdout = Tee(f)
        main()
