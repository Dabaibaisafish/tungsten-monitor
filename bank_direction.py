# -*- coding: utf-8 -*-
"""工行 / 农行 方向倾向（弱信号）+ 前瞻记录。

设计原则（都是被数据逼出来的，不是偏好）：
  1. 只用「可读、可复算」的三票：位置、利率环境、动量，权重相等，不拟合参数。
  2. 只输出「偏多 / 中性」两档，不输出「偏空」。
     原因：4 年样本里「偏空」票出现时，后 20 日上涨占比反而只有 29%~40%
     （即看跌信号在本段行情里是反向的）。给出偏空等于给出高概率错误。
  3. 每档都带「该档历史 20 日上涨占比」，和「永远猜涨」的基础概率并列。
     打不过基础概率的部分会被直接看见，不藏在模型里。
  4. 每天把当天的倾向写进 bank_pred 表（幂等），20 天后可结算真实命中，
     这才是模型后续优化的依据，而不是回测里的漂亮数字。

用法：
  python bank_direction.py            # 打印三票、倾向、历史条件胜率
  python bank_direction.py --report   # 看已积累的前瞻记录（含未结算）
  python bank_direction.py --log      # 记今日一条（由 run_all 调用）
"""
import sqlite3, sys, json, datetime as dt
from pathlib import Path

DB = Path(__file__).with_name("tungsten.db")
BANKS = [("601398", "工商银行"), ("601288", "农业银行")]
BOND = "511260"          # 十年国债ETF：债价涨 = 利率松
H = 20                   # 预测窗口（交易日）
MIN_HIST = 120           # 条件胜率至少要有这么多历史样本才展示


def _init(con):
    con.execute("""CREATE TABLE IF NOT EXISTS bank_pred(
        d TEXT, code TEXT, px REAL, vote INTEGER, lean TEXT,
        v_pos INTEGER, v_rate INTEGER, v_mom INTEGER,
        hist_rate REAL, hist_n INTEGER, base_rate REAL,
        PRIMARY KEY(d, code))""")
    con.commit()


def _ser(con, code):
    r = con.execute("SELECT d, close FROM stock_daily WHERE code=? ORDER BY d",
                    (code,)).fetchall()
    return [x[0] for x in r], [float(x[1]) for x in r]


def _votes(dates, c, bmap, i):
    """返回 (v_pos, v_rate, v_mom, dd, rate20, mom20)。i 为当日索引。"""
    lo = max(0, i - 59)
    dd = c[i] / max(c[lo:i + 1]) - 1
    mom20 = c[i] / c[i - 20] - 1 if i >= 20 else 0.0
    rate20 = 0.0
    b = bmap.get(dates[i])
    if b:
        for k in range(max(0, i - 20), i + 1):
            if dates[k] in bmap:
                rate20 = b / bmap[dates[k]] - 1
                break
    # 位置：贴新高 → 偏空；深跌（< -8%）→ 偏多；中间不给票
    v_pos = -1 if dd > -0.01 else (1 if dd < -0.08 else 0)
    # 利率：国债ETF 涨 = 利率松 = 对高股息资产偏友好
    v_rate = 1 if rate20 > 0.005 else (-1 if rate20 < -0.005 else 0)
    # 动量：正动量偏多（弱，但两票里最稳的一票）
    v_mom = 1 if mom20 > 0.02 else (-1 if mom20 < -0.02 else 0)
    return v_pos, v_rate, v_mom, dd, rate20, mom20


def _hist(dates, c, bmap, upto):
    """统计到 upto（不含）为止、各票合计档的条件上涨占比。"""
    acc = {}
    for i in range(61, upto - H):
        v = _votes(dates, c, bmap, i)
        s = v[0] + v[1] + v[2]
        key = "偏多" if s > 0 else ("偏空" if s < 0 else "中性")
        acc.setdefault(key, [0, 0])
        acc[key][0] += 1
        acc[key][1] += c[i + H] > c[i]
    tot = [0, 0]
    for k, (n, u) in acc.items():
        tot[0] += n; tot[1] += u
    return acc, (tot[1] / tot[0] if tot[0] else None)


def today(con=None, verbose=False):
    """返回 {code: {...}}，供看板与日志使用。"""
    close_me = con is None
    con = con or sqlite3.connect(DB)
    bd, bc = _ser(con, BOND)
    bmap = dict(zip(bd, bc))
    out = {}
    for code, name in BANKS:
        dates, c = _ser(con, code)
        if len(c) < 100:
            continue
        i = len(c) - 1
        v_pos, v_rate, v_mom, dd, rate20, mom20 = _votes(dates, c, bmap, i)
        s = v_pos + v_rate + v_mom
        lean_raw = "偏多" if s > 0 else ("偏空" if s < 0 else "中性")
        acc, base = _hist(dates, c, bmap, i)
        n, u = acc.get(lean_raw, (0, 0))
        rate = (u / n) if n >= MIN_HIST else None
        # 校准：票面方向未必对。用「该档历史上涨占比 - 基础概率」定最终倾向，
        # 差距不到 3 个百分点就算中性——避免把噪音当信号。
        adj = (rate - base) if (rate is not None and base) else 0.0
        lean = "偏多" if adj >= 0.03 else ("偏空" if adj <= -0.03 else "中性")
        out[code] = dict(name=name, date=dates[i], px=c[i], vote=s, lean=lean,
                         lean_raw=lean_raw, adj=adj,
                         v=(v_pos, v_rate, v_mom), dd=dd, rate20=rate20, mom20=mom20,
                         hist_rate=(u / n if n >= MIN_HIST else None), hist_n=n,
                         base_rate=base,
                         down_n=acc.get("偏空", (0, 0))[0],
                         down_rate=(acc["偏空"][1] / acc["偏空"][0]) if acc.get("偏空", (0, 0))[0] else None)
        if verbose:
            o = out[code]
            hr = f"{o['hist_rate']:.1%}" if o["hist_rate"] is not None else "—"
            print(f"{name} {code} {o['date']}   倾向：{o['lean']}")
            print(f"  三票：位置 {v_pos:+d}（距60日高点 {dd:+.1%}）｜"
                  f"利率 {v_rate:+d}（十年债20日 {rate20:+.1%}）｜"
                  f"动量 {v_mom:+d}（20日 {mom20:+.1%}） → 合计 {s:+d}（票面{lean_raw}）")
            print(f"  该档历史 {H} 日上涨 {hr}（n={n}），基础 {(base or 0):.1%}，"
                  f"差 {o['adj']:+.1%} → 校准后倾向 {o['lean']}")
    if close_me:
        con.close()
    return out


def log_today(con=None):
    """写今日一条（同日重跑覆盖，不重复计数）。"""
    close_me = con is None
    con = con or sqlite3.connect(DB)
    _init(con)
    r = today(con)
    n = 0
    for code, o in r.items():
        con.execute("INSERT OR REPLACE INTO bank_pred VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (o["date"], code, o["px"], o["vote"], o["lean"],
                     o["v"][0], o["v"][1], o["v"][2],
                     o["hist_rate"], o["hist_n"], o["base_rate"]))
        n += 1
    con.commit()
    if close_me:
        con.close()
    return n


def report(con=None):
    close_me = con is None
    con = con or sqlite3.connect(DB)
    _init(con)
    rows = con.execute(
        "SELECT d, code, lean, px, hist_rate FROM bank_pred ORDER BY d, code").fetchall()
    if not rows:
        print("暂无前瞻记录"); return
    print(f"前瞻记录 {len(rows)} 条（{rows[0][0]} ~ {rows[-1][0]}）")
    settled = failed = 0
    for code, name in BANKS:
        mine = [r for r in rows if r[1] == code]
        if not mine:
            continue
        dates, c = _ser(con, code)
        idx = {d: k for k, d in enumerate(dates)}
        print(f"\n{name} {code}：{len(mine)} 条")
        for d, _, lean, px, hr in mine:
            k = idx.get(d)
            if k is None or k + H >= len(c):
                print(f"  {d}  {lean:<4} 现价 {px:.2f}  未到期"); continue
            fwd = c[k + H] / c[k] - 1
            ok = (fwd > 0)
            settled += 1
            failed += not ok
            print(f"  {d}  {lean:<4} 现价 {px:.2f}  {H}日后 {fwd:+.1%}  "
                  f"{'✔ 对' if ok else '✘ 错'}")
    if settled:
        print(f"\n已结算 {settled} 条，上涨 {settled - failed} 条（{1 - failed / settled:.0%}）")
    if close_me:
        con.close()


if __name__ == "__main__":
    if "--log" in sys.argv:
        print("银行方向日志", log_today(), "条")
    elif "--report" in sys.argv:
        report()
    elif "--json" in sys.argv:
        print(json.dumps(today(), ensure_ascii=False, default=str))
    else:
        today(verbose=True)
