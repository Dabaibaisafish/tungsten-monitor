# -*- coding: utf-8 -*-
"""弹性区间回测：对比「政策单因子」与「政策+钨价动量双因子」两套口径。

口径（避免未来信息，与 model.py 一致）：
  对每个交易日 t（要求 t+H 的收盘已存在）：
    1. 政策溢价 p_t：t 当天起 90 天内政策（一级 3%/条，二级 0.5%/条，封顶 12%）
    2. 钨价动量 r_t：t 当天可见现货中值，相对 10 天前最近中值的涨跌幅
    3. 旧口径（政策单因子）：区间 = close×[1+β低·p, 1+β高·p]
    4. 新口径（双因子）：区间 = close×[1+β低·p+β钨·r, 1+β高·p+β钨·r]
    5. 对照 close_{t+H}：落入区间 / 低于下限 / 高于上限；方向：中值多空 vs 实际涨跌
  样本分组：
    - 政策日（p>0）：模型真正给出方向判断的子集，主对比口径
    - 平价日（p≈0）：基准漂移对照，不计命中
  H ∈ {5, 10, 20} 个交易日；样本不足的窗口自动跳过。

注意：规则模型的事后对照，样本随每日运行积累；样本少时结论不可靠。
不构成投资建议。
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


def spot_series(con):
    rows = con.execute(
        "SELECT d, mid FROM price WHERE item='钨精矿55%' ORDER BY d").fetchall()
    return [(d, float(m)) for d, m in rows]


def premium_on(con, day):
    """回到 day 当天重算政策溢价（政策日期 ∈ [day-90 天, day]）。"""
    since = (dt.date.fromisoformat(day) - dt.timedelta(days=90)).isoformat()
    n1, n2 = con.execute(
        "SELECT SUM(level=1), SUM(level=2) FROM policy WHERE d>=? AND d<=?",
        (since, day)).fetchone()
    n1, n2 = n1 or 0, n2 or 0
    p = min(CONF["cap"], n1 * CONF["bump1"] + n2 * CONF["bump2"])
    return p, n1, n2


def momentum_on(spot, day, window=None):
    """截至 day 的钨价动量，口径同 model.tung_momentum。"""
    window = window or CONF["tung_window"]
    past = [(d, m) for d, m in spot if d <= day]
    if len(past) < 2:
        return 0.0
    latest = past[-1][1]
    cutoff = (dt.date.fromisoformat(day) - dt.timedelta(days=window)).isoformat()
    base_list = [m for d, m in past if d <= cutoff]
    base = base_list[-1] if base_list else past[0][1]
    return latest / base - 1 if base else 0.0


def _agg(samples, key_mid, key_pos, key_dir):
    """汇总一组样本的命中、方向、隐含收益与中值偏差。"""
    n = len(samples)
    if not n:
        return None
    inside = sum(s[key_pos] == "inside" for s in samples)
    dir_ok = sum(s[key_dir] for s in samples)
    implied = sum(s[key_mid] / s["close"] - 1 for s in samples) / n
    mae = sum(abs(s[key_mid] - s["fwd"]) / s["fwd"] for s in samples) / n
    return {"n": n, "inside": inside, "dir_ok": dir_ok,
            "implied": implied, "mae": mae,
            "hit_pct": inside / n, "dir_pct": dir_ok / n}


def evaluate(con, code):
    bs = bars(con, code)
    spot = spot_series(con)
    b1, b2 = CONF["beta"][code]
    bt = CONF["beta_tung"][code]
    out = {}

    for H in HORIZONS:
        samples = []
        for i, (d, close) in enumerate(bs):
            if i + H >= len(bs):
                continue
            _fd, fwd = bs[i + H]
            p, _n1, _n2 = premium_on(con, d)
            rt = momentum_on(spot, d)

            # 旧口径：政策单因子
            lo0 = close * (1 + b1 * p)
            hi0 = close * (1 + b2 * p)
            mid0 = (lo0 + hi0) / 2
            # 新口径：政策 + 钨价动量
            shift = bt * rt
            lo1 = close * (1 + b1 * p + shift)
            hi1 = close * (1 + b2 * p + shift)
            mid1 = (lo1 + hi1) / 2

            ret = fwd / close - 1
            samples.append({
                "d": d, "p": p, "ret": ret, "close": close, "fwd": fwd,
                "mid0": mid0, "mid1": mid1,
                "pos0": ("inside" if lo0 <= fwd <= hi0 else
                         "below" if fwd < lo0 else "above"),
                "pos1": ("inside" if lo1 <= fwd <= hi1 else
                         "below" if fwd < lo1 else "above"),
                "dir0": (mid0 > close) == (ret > 0),
                "dir1": (mid1 > close) == (ret > 0),
            })

        if not samples:
            out[H] = None
            continue

        active = [s for s in samples if s["p"] > 1e-9]
        flat = [s for s in samples if s["p"] <= 1e-9]

        old = _agg(active, "mid0", "pos0", "dir0")
        new = _agg(active, "mid1", "pos1", "dir1")
        old_all = _agg(samples, "mid0", "pos0", "dir0")
        new_all = _agg(samples, "mid1", "pos1", "dir1")

        out[H] = {
            "n": len(samples), "n_active": len(active), "n_flat": len(flat),
            "old": old, "new": new, "old_all": old_all, "new_all": new_all,
            "avg_ret_active": (sum(s["ret"] for s in active) / len(active)
                               if active else None),
        }
    return out


def save_log(con, results):
    """每日把回测快照落库（新口径），便于后续复盘样本积累。"""
    con.execute("""CREATE TABLE IF NOT EXISTS backtest_log(
        d TEXT, code TEXT, horizon INTEGER, n INTEGER, active_n INTEGER,
        active_inside_pct REAL, dir_pct REAL, avg_ret REAL, avg_implied REAL,
        avg_ret_active REAL, PRIMARY KEY(d, code, horizon))""")
    today = dt.date.today().isoformat()
    for code, res in results.items():
        for H, r in res.items():
            if not r:
                continue
            nw = r["new"] or {}
            con.execute("""INSERT OR REPLACE INTO backtest_log
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (today, code, H, r["n"], r["n_active"],
                 None if not nw else round(nw["hit_pct"], 4),
                 None if not nw else round(nw["dir_pct"], 4),
                 None if r["avg_ret_active"] is None else round(r["avg_ret_active"], 4),
                 None if not nw else round(nw["implied"], 4),
                 None if r["avg_ret_active"] is None else round(r["avg_ret_active"], 4)))
    con.commit()


def summary():
    """返回 {code: {H: 指标}}，并把当日快照写入 backtest_log。"""
    con = sqlite3.connect(DB)
    results = {code: evaluate(con, code) for code in CONF["beta"]}
    save_log(con, results)
    con.close()
    return results


def _fmt(a, tag):
    if not a:
        return f"{tag} 样本 0"
    return (f"{tag} 命中 {a['inside']}/{a['n']}（{a['hit_pct']:.0%}），"
            f"方向 {a['dir_ok']}/{a['n']}（{a['dir_pct']:.0%}），"
            f"偏差 {a['mae']:.1%}")


if __name__ == "__main__":
    res = summary()
    for code, by_h in res.items():
        print(f"\n{NAMES[code]} {code}")
        for H, r in by_h.items():
            if not r:
                print(f"  {H:2d} 日：样本不足")
                continue
            print(f"  {H:2d} 日：总样本 {r['n']}（政策日 {r['n_active']} / 平价日 {r['n_flat']}）")
            print(f"    旧口径（政策）　{_fmt(r['old'], '')}")
            print(f"    新口径（双因子）{_fmt(r['new'], '')}")
