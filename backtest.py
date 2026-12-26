# -*- coding: utf-8 -*-
"""弹性区间回测：政策 + 钨价动量双因子口径，对照未来实际收盘。

口径（避免未来信息，与 model.py 一致）：
  对每个交易日 t（要求 t+H 的收盘已存在）：
    1. 政策溢价 p_t：t 当天起 90 天内政策（一级 3%/条，二级 0.5%/条，封顶 12%）
    2. 钨价动量 r_t：t 当天可见现货中值，相对 10 天前最近中值的涨跌幅
    3. 区间 = close×[1+β低·p+β钨·r, 1+β高·p+β钨·r]
    4. 对照 close_{t+H}：落入区间 / 低于下限 / 高于上限；方向：中值多空 vs 实际涨跌
  样本分组：
    - 政策日（p>0）：模型真正给出方向判断的子集，主对比口径
    - 平价日（p≈0）：基准漂移对照，不计命中
  H ∈ {5, 10, 20} 个交易日；样本不足的窗口自动跳过。

主口径指标（agg）：
  hit_pct    区间命中率：实际收盘落入弹性区间比例
  dir_pct    方向一致率：看涨/看跌方向正确比例
  acc_tol    价格准确数：中值与远期收盘偏差 ≤ ACC_TOL 的样本数
  mae        中值偏差：中值 vs 远期收盘平均绝对百分比偏差（越小越准）
  acc_mae    1 − MAE，由平均偏差换算的整体精度

并行对照（不替换主口径，仅记录）：
  base（基线）：
    - 随机方向基线：理论 50%（抛硬币），用于对照 dir_pct
    - 朴素方向：以钨价动量正负预测股票涨跌，不看政策
    - 等宽中性区间：与模型区间同宽、中心放在当日收盘，检验模型中心点是否带来增益
    - 昨收基准：直接用当日收盘当预测，MAE0 / ±3% 准确率作为价格基准
  adapt（波动率自适应区间）：
    - 中心仍取模型中值，半宽 = K × 近 20 日收益标准差 × √H，设 2% 下限
    - 仅并行记录命中率与平均半宽，主区间口径不变

注意：规则模型的事后对照，样本随每日运行积累；样本少时结论不可靠。
不构成投资建议。
"""
import sqlite3, datetime as dt, math, statistics
from pathlib import Path
from model import CONF
import tungsten_series as ts

DB = Path(__file__).with_name("tungsten.db")
HORIZONS = (5, 10, 20)
NAMES = {"002378": "章源钨业", "000657": "中钨高新"}
ACC_TOL = 0.03  # 价格准确率容差：中值与远期收盘偏差 ≤3% 记为「价格预测准确」
VOL_WIN = 20        # 自适应区间：trailing 波动率窗口（交易日）
ADAPT_K = 1.15      # 自适应区间半宽 = K × σ × √H
# K=1.15 由 4 年 9000+ 样本标定（覆盖率≈68~72%）。45 天短样本会误标成 0.75，勿用短样本调参。
ADAPT_FLOOR = 0.02  # 自适应半宽下限 2%，避免低波动日区间过窄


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


def momentum_at(con, day, window=None):
    """按「当日可用的最新序列」算动量：65% 优先，断更则降级 55%。

    与 model.tung_momentum 共用 tungsten_series，保证看板、回测、日报同一个数。
    """
    d = dt.date.fromisoformat(day)
    _item, pts, _info = ts.pick(con, d)
    if not pts:
        return 0.0
    return ts.momentum(pts, day, window or CONF["tung_window"])


def _trailing_vol(bs, i, win):
    """截至第 i 根 K 线（不含未来）的日收益标准差；样本不足返回 None。"""
    lo = max(1, i - win + 1)
    rets = [bs[j][1] / bs[j - 1][1] - 1 for j in range(lo, i + 1)]
    if len(rets) < 6:
        return None
    return statistics.pstdev(rets)


def _agg(samples, key_mid, key_pos, key_dir):
    """汇总一组样本：命中、方向、隐含收益、中值偏差与价格准确率。"""
    n = len(samples)
    if not n:
        return None
    inside = sum(s[key_pos] == "inside" for s in samples)
    dir_ok = sum(s[key_dir] for s in samples)
    implied = sum(s[key_mid] / s["close"] - 1 for s in samples) / n
    devs = [abs(s[key_mid] / s["fwd"] - 1) for s in samples]
    mae = sum(devs) / n
    acc_tol = sum(d <= ACC_TOL for d in devs)
    return {"n": n, "inside": inside, "dir_ok": dir_ok,
            "implied": implied, "mae": mae,
            "acc_tol": acc_tol, "acc_tol_pct": acc_tol / n,
            "acc_mae": 1 - mae,
            "hit_pct": inside / n, "dir_pct": dir_ok / n}


def _agg_base(samples):
    """基线对照：朴素方向、等宽中性区间命中、昨收基准偏差与 ±3% 准确率。"""
    n = len(samples)
    if not n:
        return None
    naive = sum(s["dir_naive"] for s in samples)
    hit0 = sum(s["pos0"] == "inside" for s in samples)
    dev0 = [abs(s["fwd"] / s["close"] - 1) for s in samples]
    mae0 = sum(dev0) / n
    acc0 = sum(d <= ACC_TOL for d in dev0)
    return {"n": n, "dir_naive_ok": naive, "dir_naive_pct": naive / n,
            "hit0": hit0, "hit0_pct": hit0 / n,
            "mae0": mae0, "acc_tol0": acc0, "acc_tol0_pct": acc0 / n}


def _agg_adapt(samples):
    """自适应区间对照：命中率 + 平均半宽（中心仍为模型中值，价格偏差沿用主口径）。"""
    n = len(samples)
    if not n:
        return None
    inside = sum(s["pos_ad"] == "inside" for s in samples)
    widths = [s["w_ad"] for s in samples]
    return {"n": n, "inside_ad": inside, "hit_pct_ad": inside / n,
            "avg_width": sum(widths) / n}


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
            rt = momentum_at(con, d)

            shift = bt * rt
            lo = close * (1 + b1 * p + shift)
            hi = close * (1 + b2 * p + shift)
            mid = (lo + hi) / 2

            ret = fwd / close - 1
            dir_main = (mid > close) == (ret > 0)

            # 基线 1：等宽中性区间（与模型同宽，中心放在当日收盘）
            w_model = (hi - lo) / (2 * close)
            lo0, hi0 = close * (1 - w_model), close * (1 + w_model)
            pos0 = ("inside" if lo0 <= fwd <= hi0 else
                    "below" if fwd < lo0 else "above")
            # 基线 2：朴素方向（动量正负），随机方向理论基线 50%
            dir_naive = (rt > 0) == (ret > 0)

            # 并行口径：波动率自适应区间（中心 = 模型中值，半宽随 trailing 波动）
            sig = _trailing_vol(bs, i, VOL_WIN)
            if sig is None:
                w_ad = w_model
            else:
                w_ad = max(ADAPT_K * sig * math.sqrt(H), ADAPT_FLOOR)
            lo_ad, hi_ad = mid * (1 - w_ad), mid * (1 + w_ad)
            pos_ad = ("inside" if lo_ad <= fwd <= hi_ad else
                      "below" if fwd < lo_ad else "above")

            samples.append({
                "d": d, "p": p, "ret": ret, "close": close, "fwd": fwd,
                "mid": mid, "rt": rt,
                "pos": ("inside" if lo <= fwd <= hi else
                        "below" if fwd < lo else "above"),
                "dir": dir_main,
                "pos0": pos0, "dir_naive": dir_naive,
                "w_ad": w_ad, "pos_ad": pos_ad,
            })

        if not samples:
            out[H] = None
            continue

        active = [s for s in samples if s["p"] > 1e-9]
        flat = [s for s in samples if s["p"] <= 1e-9]

        out[H] = {
            "n": len(samples), "n_active": len(active), "n_flat": len(flat),
            "agg": _agg(active, "mid", "pos", "dir"),
            "agg_all": _agg(samples, "mid", "pos", "dir"),
            "base": _agg_base(active),
            "adapt": _agg_adapt(active),
            "avg_ret_active": (sum(s["ret"] for s in active) / len(active)
                               if active else None),
        }
    return out


def save_log(con, results):
    """每日把回测快照落库，便于后续复盘样本积累。"""
    con.execute("""CREATE TABLE IF NOT EXISTS backtest_log(
        d TEXT, code TEXT, horizon INTEGER, n INTEGER, active_n INTEGER,
        active_inside_pct REAL, dir_pct REAL, avg_ret REAL, avg_implied REAL,
        avg_ret_active REAL, mae REAL, acc_tol_pct REAL,
        base_dir_naive_pct REAL, base_hit_pct REAL, base_mae REAL,
        base_acc_tol_pct REAL, adapt_hit_pct REAL, adapt_width REAL,
        PRIMARY KEY(d, code, horizon))""")
    cols = {r[1] for r in con.execute("PRAGMA table_info(backtest_log)")}
    for c, typ in (("mae", "REAL"), ("acc_tol_pct", "REAL"),
                   ("base_dir_naive_pct", "REAL"), ("base_hit_pct", "REAL"),
                   ("base_mae", "REAL"), ("base_acc_tol_pct", "REAL"),
                   ("adapt_hit_pct", "REAL"), ("adapt_width", "REAL")):
        if c not in cols:
            con.execute(f"ALTER TABLE backtest_log ADD COLUMN {c} {typ}")
    today = dt.date.today().isoformat()
    for code, res in results.items():
        for H, r in res.items():
            if not r:
                continue
            a = r["agg"] or {}
            b = r["base"] or {}
            ad = r["adapt"] or {}
            con.execute("""INSERT OR REPLACE INTO backtest_log
                (d, code, horizon, n, active_n, active_inside_pct, dir_pct,
                 avg_ret, avg_implied, avg_ret_active, mae, acc_tol_pct,
                 base_dir_naive_pct, base_hit_pct, base_mae, base_acc_tol_pct,
                 adapt_hit_pct, adapt_width)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (today, code, H, r["n"], r["n_active"],
                 None if not a else round(a["hit_pct"], 4),
                 None if not a else round(a["dir_pct"], 4),
                 None if r["avg_ret_active"] is None else round(r["avg_ret_active"], 4),
                 None if not a else round(a["implied"], 4),
                 None if r["avg_ret_active"] is None else round(r["avg_ret_active"], 4),
                 None if not a else round(a["mae"], 4),
                 None if not a else round(a["acc_tol_pct"], 4),
                 None if not b else round(b["dir_naive_pct"], 4),
                 None if not b else round(b["hit0_pct"], 4),
                 None if not b else round(b["mae0"], 4),
                 None if not b else round(b["acc_tol0_pct"], 4),
                 None if not ad else round(ad["hit_pct_ad"], 4),
                 None if not ad else round(ad["avg_width"], 4)))
    con.commit()


def summary():
    """返回 {code: {H: 指标}}，并把当日快照写入 backtest_log。"""
    con = sqlite3.connect(DB)
    results = {code: evaluate(con, code) for code in CONF["beta"]}
    save_log(con, results)
    con.close()
    return results


def _fmt(a):
    if not a:
        return "样本 0"
    return (f"命中 {a['inside']}/{a['n']}（{a['hit_pct']:.0%}），"
            f"方向 {a['dir_ok']}/{a['n']}（{a['dir_pct']:.0%}），"
            f"价格准确 {a['acc_tol']}/{a['n']}（±{ACC_TOL:.0%}，{a['acc_tol_pct']:.0%}），"
            f"精度 {a['acc_mae']:.0%}，偏差 {a['mae']:.1%}")


def _fmt_compare(b, ad):
    """并行对照口径（基线 + 自适应区间），不并入主口径指标。"""
    parts = []
    if b:
        parts.append(
            f"对照｜等宽中性区间命中 {b['hit0']}/{b['n']}，"
            f"昨收基准偏差 {b['mae0']:.1%}（±3% 准 {b['acc_tol0']}/{b['n']}），"
            f"朴素方向 {b['dir_naive_ok']}/{b['n']}（随机基线 50%）")
    if ad:
        parts.append(
            f"自适应区间命中 {ad['inside_ad']}/{ad['n']}，平均半宽 {ad['avg_width']:.1%}")
    return "；".join(parts)


if __name__ == "__main__":
    res = summary()
    for code, by_h in res.items():
        print(f"\n{NAMES[code]} {code}")
        for H, r in by_h.items():
            if not r:
                print(f"  {H:2d} 日：样本不足")
                continue
            print(f"  {H:2d} 日：总样本 {r['n']}（政策日 {r['n_active']} / 平价日 {r['n_flat']}）")
            print(f"    主口径：{_fmt(r['agg'])}")
            cmp_txt = _fmt_compare(r["base"], r["adapt"])
            if cmp_txt:
                print(f"    {cmp_txt}")
