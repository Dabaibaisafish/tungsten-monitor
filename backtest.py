# -*- coding: utf-8 -*-
"""弹性区间回测：历史每日区间 vs 未来实际收盘价，评估匹配度。

口径（与 model.py 保持一致）：
  对每个交易日 t（要求 t+H 的收盘已存在）：
    1. 按 t 当时起 90 天内的政策重算溢价 p_t（一级 3%/条，二级 0.5%/条，封顶 12%）
    2. 区间 = close_t × [1+β低·p_t, 1+β高·p_t]
    3. 比较 close_{t+H}：落入区间 / 低于下限 / 高于上限
  样本分两组：
    - 政策日（p_t>0）：区间上移，才算模型真正给出的方向性判断；
      统计区间命中、方向一致（p>0 看涨 vs 实际收益方向）、实际收益 vs 隐含收益。
    - 平价日（p_t≈0）：区间收缩为当日收盘价，只作基准漂移对照，不计命中。
  H ∈ {5, 10, 20} 个交易日；样本不足的窗口自动跳过。

注意：这是规则模型的事后对照，样本随每日运行积累；样本少时结论不可靠。
比较基准为日线收盘价；不构成投资建议。
"""
import sqlite3, datetime as dt
from pathlib import Path
from model import CONF

DB = Path(__file__).with_name("tungsten.db")
HORIZONS = (5, 10, 20)
NAMES = {"002378": "章源钨业", "000657": "中钨高新"}


def bars(con, code):
    rows = con.execute(
        "SELECT d, close FROM stock_daily WHERE code=? ORDER BY d", (code,)).fetchall()
    return [(d, float(c)) for d, c in rows]


def premium_on(con, day):
    """回到 day 当天重算政策溢价（政策日期 ∈ [day-90 天, day]）。"""
    since = (dt.date.fromisoformat(day) - dt.timedelta(days=90)).isoformat()
    n1, n2 = con.execute(
        "SELECT SUM(level=1), SUM(level=2) FROM policy WHERE d>=? AND d<=?",
        (since, day)).fetchone()
    n1, n2 = n1 or 0, n2 or 0
    p = min(CONF["cap"], n1 * CONF["bump1"] + n2 * CONF["bump2"])
    return p, n1, n2


def evaluate(con, code):
    bs = bars(con, code)
    out = {}
    for H in HORIZONS:
        samples = []
        for i, (d, close) in enumerate(bs):
            if i + H >= len(bs):
                continue
            _fd, fwd_close = bs[i + H]
            p, _n1, _n2 = premium_on(con, d)
            b1, b2 = CONF["beta"][code]
            lo = close * (1 + b1 * p)
            hi = close * (1 + b2 * p)
            mid = (lo + hi) / 2
            ret = fwd_close / close - 1
            implied = mid / close - 1
            if fwd_close < lo:
                pos = "below"
            elif fwd_close > hi:
                pos = "above"
            else:
                pos = "inside"
            samples.append({"d": d, "p": p, "ret": ret, "implied": implied,
                            "pos": pos, "close": close, "fwd": fwd_close})
        if not samples:
            out[H] = None
            continue

        n = len(samples)
        active = [s for s in samples if s["p"] > 1e-9]
        flat = [s for s in samples if s["p"] <= 1e-9]

        a_inside = sum(s["pos"] == "inside" for s in active)
        a_below = sum(s["pos"] == "below" for s in active)
        a_above = sum(s["pos"] == "above" for s in active)
        dir_ok = sum((s["p"] > 0) == (s["ret"] > 0) for s in active)

        def mean(xs, k):
            return sum(s[k] for s in xs) / len(xs) if xs else None

        out[H] = {
            "n": n,
            "n_active": len(active), "n_flat": len(flat),
            "active_inside": a_inside, "active_below": a_below, "active_above": a_above,
            "active_inside_pct": (a_inside / len(active) if active else None),
            "dir_n": len(active), "dir_ok": dir_ok,
            "dir_pct": (dir_ok / len(active) if active else None),
            "avg_ret": mean(samples, "ret"),
            "avg_implied": mean(samples, "implied"),
            "avg_ret_active": mean(active, "ret"),
            "avg_implied_active": mean(active, "implied"),
            "avg_ret_flat": mean(flat, "ret"),
        }
    return out


def save_log(con, results):
    """每日把回测快照落库，便于后续复盘样本积累情况。"""
    con.execute("""CREATE TABLE IF NOT EXISTS backtest_log(
        d TEXT, code TEXT, horizon INTEGER, n INTEGER, active_n INTEGER,
        active_inside_pct REAL, dir_pct REAL, avg_ret REAL, avg_implied REAL,
        avg_ret_active REAL, PRIMARY KEY(d, code, horizon))""")
    today = dt.date.today().isoformat()
    for code, res in results.items():
        for H, r in res.items():
            if not r:
                continue
            con.execute("""INSERT OR REPLACE INTO backtest_log
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (today, code, H, r["n"], r["n_active"],
                 None if r["active_inside_pct"] is None else round(r["active_inside_pct"], 4),
                 None if r["dir_pct"] is None else round(r["dir_pct"], 4),
                 round(r["avg_ret"], 4), round(r["avg_implied"], 4),
                 None if r["avg_ret_active"] is None else round(r["avg_ret_active"], 4)))
    con.commit()


def summary():
    """返回 {code: {H: 指标}}，并把当日快照写入 backtest_log。"""
    con = sqlite3.connect(DB)
    results = {code: evaluate(con, code) for code in CONF["beta"]}
    save_log(con, results)
    con.close()
    return results


if __name__ == "__main__":
    res = summary()
    for code, by_h in res.items():
        print(f"\n{NAMES[code]} {code}")
        for H, r in by_h.items():
            if not r:
                print(f"  {H:2d} 日：样本不足")
                continue
            if r["n_active"]:
                dir_txt = f"方向一致 {r['dir_ok']}/{r['dir_n']} = {r['dir_pct']:.0%}"
                inside_txt = (f"政策日命中 {r['active_inside']}/{r['n_active']} "
                              f"= {r['active_inside_pct']:.0%}")
                ret_txt = (f"政策日实际 {r['avg_ret_active']:+.1%} / 隐含 {r['avg_implied_active']:+.1%}")
            else:
                dir_txt = "政策日样本 0"
                inside_txt = ret_txt = ""
            flat_txt = (f"平价日均收益 {r['avg_ret_flat']:+.1%}" if r["avg_ret_flat"] is not None else "")
            print(f"  {H:2d} 日：总样本 {r['n']}（政策日 {r['n_active']} / 平价日 {r['n_flat']}）　"
                  f"{inside_txt}　{dir_txt}　{ret_txt}　{flat_txt}")
