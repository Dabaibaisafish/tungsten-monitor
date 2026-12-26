# -*- coding: utf-8 -*-
"""影子回测（只读，不参与日报推送）。

目的：在不改动 run_all.py / dashboard.py 主口径的前提下，并行比较几套候选口径，
回答两个问题：
  1. 政策溢价（存量口径）到底给模型带来了多少增量？
  2. 把区间宽度改成波动率驱动后，命中率与宽度的真实权衡是什么？

对比的「中心点」候选：
  C0 现状      center = close × (1 + β政策中值·p + β钨·r)      存量政策 + 动量
  C1 仅动量    center = close × (1 + β钨·r)                    政策退出数值
  C2 零信息    center = close                                  直接用昨收

对比的「区间宽度」候选：
  W0 现状      按政策溢价撑开的窄区间（与主口径一致）
  W1 波动率    半宽 = K × 近 VOL_WIN 日收益标准差 × √H，设下限

指标：
  MAE      中值/中心 vs 远期收盘 的平均绝对百分比偏差（越小越好）
  ±3%准    偏差 ≤ 3% 的样本数
  方向     看涨/看跌与远期涨跌一致的比例（随机基线 50%）
  命中     远期收盘落入区间的比例
  半宽     区间平均半宽（命中率必须与它一起看）

注意：样本为滚动重叠窗口，有效独立样本量 ≈ n / H，远小于表面 n。
     本脚本只读取数据库，不写入任何表，不影响日报。
     规则计算记录，不构成投资建议。
"""
import sqlite3, math, statistics
from pathlib import Path
import backtest
from model import CONF

DB = Path(__file__).with_name("tungsten.db")
HORIZONS = (5, 10)
ACC_TOL = 0.03
VOL_WIN = 20
K_LIST = (0.5, 0.75, 1.0, 1.5, 2.0)   # 波动率区间倍数扫描
K_DEFAULT = 1.0
WIDTH_FLOOR = 0.02
NAMES = {"002378": "章源钨业", "000657": "中钨高新"}


def _stats(pairs):
    """pairs: [(center_ret, actual_ret)] → MAE / ±3% / 方向 / 平均预测。"""
    n = len(pairs)
    if not n:
        return None
    # MAE 统一为看板口径（价格空间 |中值/远期收盘-1|），而非收益率空间
    dev = [abs(c - a) / (1 + a) for c, a in pairs]
    return {
        "n": n,
        "mae": statistics.mean(dev),
        "acc": sum(d <= ACC_TOL for d in dev),
        "dir_ok": sum((c > 0) == (a > 0) for c, a in pairs),
        "mean_pred": statistics.mean(c for c, _ in pairs),
        "mean_act": statistics.mean(a for _, a in pairs),
    }


def _hit(rows):
    """rows: [(lo, hi, fwd, close)] → 命中数 / 平均半宽。"""
    n = len(rows)
    if not n:
        return None
    ins = sum(lo <= f <= hi for lo, hi, f, _ in rows)
    w = statistics.mean((hi - lo) / (2 * c) for lo, hi, _, c in rows)
    return {"n": n, "inside": ins, "hit": ins / n, "width": w}


def run(H, K=K_DEFAULT):
    con = sqlite3.connect(DB)
    out = {}
    for code in CONF["beta"]:
        bs = backtest.bars(con, code)
        spot = backtest.spot_series(con)
        b1, b2 = CONF["beta"][code]
        bm = (b1 + b2) / 2
        bt = CONF["beta_tung"][code]

        c0, c1, c2 = [], [], []          # 中心点候选
        h_narrow, h_sig_c0, h_sig_c1 = [], [], []   # 区间候选
        for i, (d, close) in enumerate(bs):
            if i + H >= len(bs):
                continue
            _fd, fwd = bs[i + H]
            p, _n1, _n2 = backtest.premium_on(con, d)
            rt = backtest.momentum_on(spot, d)

            mid_c0 = close * (1 + bm * p + bt * rt)
            mid_c1 = close * (1 + bt * rt)
            mid_c2 = close
            act = fwd / close - 1

            c0.append((mid_c0 / close - 1, act))
            c1.append((mid_c1 / close - 1, act))
            c2.append((mid_c2 / close - 1, act))

            # W0 现状窄区间（与主口径一致）
            lo0 = close * (1 + b1 * p + bt * rt)
            hi0 = close * (1 + b2 * p + bt * rt)
            h_narrow.append((lo0, hi0, fwd, close))

            # W1 波动率区间（分别套在 C0 / C1 中心上）
            sig = backtest._trailing_vol(bs, i, VOL_WIN)
            w = max(K * sig * math.sqrt(H), WIDTH_FLOOR) if sig else (hi0 - lo0) / (2 * close)
            h_sig_c0.append((mid_c0 * (1 - w), mid_c0 * (1 + w), fwd, close))
            h_sig_c1.append((mid_c1 * (1 - w), mid_c1 * (1 + w), fwd, close))

        out[code] = {
            "center": {"C0 现状": _stats(c0), "C1 仅动量": _stats(c1), "C2 零信息": _stats(c2)},
            "interval": {"C0×W0 现状区间": _hit(h_narrow),
                         "C0×W1 政策中心+波动宽": _hit(h_sig_c0),
                         "C1×W1 动量中心+波动宽": _hit(h_sig_c1)},
            # 常数策略基线：永远猜涨或永远猜跌取优，方向能力的真实门槛
            "const_base": max(statistics.mean(a > 0 for _, a in c0),
                              1 - statistics.mean(a > 0 for _, a in c0)),
            "up_rate": statistics.mean(a > 0 for _, a in c0),
            "n_eff": max(1, len(c0) // H),
        }
    con.close()
    return out


def k_sweep(H):
    """K 扫描：只看「动量中心 + 波动宽」，展示命中率与宽度的权衡。"""
    con = sqlite3.connect(DB)
    out = {}
    for code in CONF["beta"]:
        bs = backtest.bars(con, code)
        spot = backtest.spot_series(con)
        bt = CONF["beta_tung"][code]
        base = []
        for i, (d, close) in enumerate(bs):
            if i + H >= len(bs):
                continue
            _fd, fwd = bs[i + H]
            rt = backtest.momentum_on(spot, d)
            sig = backtest._trailing_vol(bs, i, VOL_WIN)
            if sig is None:
                continue
            base.append((close * (1 + bt * rt), sig, fwd))
        rows = []
        for K in K_LIST:
            items = [(max(K * s * math.sqrt(H), WIDTH_FLOOR), m, f) for m, s, f in base]
            hits = sum(m * (1 - w) <= f <= m * (1 + w) for w, m, f in items)
            rows.append((K, hits / len(items), statistics.mean(w for w, _, _ in items)))
        out[code] = rows
    con.close()
    return out


def event_study():
    """政策事件前后的股价反应（事件研究，每个事件 1 个独立观测）。同一天多条政策合并。"""
    con = sqlite3.connect(DB)
    events = con.execute("SELECT d, level, title FROM policy ORDER BY d").fetchall()
    merged = {}
    for d, lv, title in events:
        m = merged.setdefault(d, {"d": d, "levels": [], "titles": []})
        m["levels"].append(lv)
        m["titles"].append((title or "")[:30])
    out = []
    for d, m in merged.items():
        rec = {"d": d, "level": "+".join(f"L{x}" for x in sorted(m["levels"])),
               "title": "；".join(m["titles"]), "stocks": {}}
        for code in CONF["beta"]:
            bs = backtest.bars(con, code)
            idx = next((i for i, (dd, _c) in enumerate(bs) if dd >= d), None)
            if idx is None:
                continue
            l, r = max(0, idx - 5), min(len(bs) - 1, idx + 5)
            if r <= idx:
                rec["stocks"][code] = None
                continue
            rec["stocks"][code] = {"from": bs[l][0], "to": bs[r][0],
                                   "chg": bs[r][1] / bs[l][1] - 1,
                                   "done": r == idx + 5}
        out.append(rec)
    con.close()
    return out


def build_report():
    L = []
    A = L.append
    A("# 钨价模型影子回测报告")
    A("")
    A("只读对比，不影响日报推送口径。样本为滚动重叠窗口，有效独立样本量 ≈ n / H。")
    A("")
    A("> **2026-12-24 更正**：本报告仅 45 个交易日样本。后续用 4 年 9000+ 样本复核"
      "（`shadow_long.md`）推翻了此处的 K 标定——K=0.75 在长样本上只能覆盖 52%，"
      "正确值约 1.15。结论以 `shadow_long.md` 与 `shadow_v2.md` 为准。")
    A("")
    for H in HORIZONS:
        res = run(H)
        A(f"## H = {H} 个交易日（每只股票样本 n≈{res['002378']['center']['C0 现状']['n']}，"
          f"有效独立样本 ≈{res['002378']['center']['C0 现状']['n'] // H}）")
        A("")
        A("### 一、中心点候选（决定方向与偏差）")
        A("")
        A("| 中心口径 | 股票 | MAE | ±3%准 | 方向 | 平均预测 | 平均实际 | 系统性偏差 |")
        A("|---|---|---|---|---|---|---|---|")
        for code, name in NAMES.items():
            for label, s in res[code]["center"].items():
                bias = s["mean_pred"] - s["mean_act"]
                A(f"| {label} | {name} | {s['mae']:.2%} | {s['acc']}/{s['n']} | "
                  f"{s['dir_ok']}/{s['n']}（{s['dir_ok']/s['n']:.0%}） | "
                  f"{s['mean_pred']:+.2%} | {s['mean_act']:+.2%} | {bias:+.2%} |")
        A("")
        A("**常数策略基线**（永远猜涨或永远猜跌取优，方向能力的真实门槛；"
          "对照「永远涨/跌」而非 50% 抛硬币）：")
        A("")
        for code, name in NAMES.items():
            r = res[code]
            s0 = r["center"]["C0 现状"]
            se = (0.5 / math.sqrt(r["n_eff"])) * 100
            A(f"- {name}：涨占比 {r['up_rate']:.0%} → 常数基线 **{r['const_base']:.0%}**；"
              f"现状 C0 {s0['dir_ok']/s0['n']:.0%}，超出 {s0['dir_ok']/s0['n']-r['const_base']:+.0%}；"
              f"有效独立样本 ≈{r['n_eff']}，比例标准误约 ±{se:.0f}pp")
        A("")
        A("### 二、区间候选（决定命中率）")
        A("")
        A("| 区间口径 | 股票 | 命中 | 平均半宽 |")
        A("|---|---|---|---|")
        for code, name in NAMES.items():
            for label, s in res[code]["interval"].items():
                A(f"| {label} | {name} | {s['inside']}/{s['n']}（{s['hit']:.0%}） | {s['width']:.1%} |")
        A("")
        A("### 三、K 扫描（动量中心 + 波动率区间）")
        A("")
        A("| K | 章源 命中 | 章源 半宽 | 中钨 命中 | 中钨 半宽 |")
        A("|---|---|---|---|---|")
        sw = k_sweep(H)
        for k, (k0, h0, w0), (k1, h1, w1) in zip(K_LIST, sw["002378"], sw["000657"]):
            A(f"| {k} | {h0:.0%} | {w0:.1%} | {h1:.0%} | {w1:.1%} |")
        A("")

    A("## 四、政策事件研究（每事件 1 个独立观测）")
    A("")
    A("| 事件日 | 级别 | 事件 | 章源 前后5日 | 中钨 前后5日 |")
    A("|---|---|---|---|---|")
    for ev in event_study():
        cells = []
        for code in ("002378", "000657"):
            s = ev["stocks"].get(code)
            if not s:
                cells.append("—")
            else:
                mark = "" if s["done"] else "*"
                cells.append(f"{s['chg']:+.1%}{mark}")
        A(f"| {ev['d']} | {ev['level']} | {ev['title']} | {cells[0]} | {cells[1]} |")
    A("")
    A("\\* 5 日窗口尚未走满，取已有数据。")
    A("")
    A("> 规则计算记录，不构成投资建议。")
    return "\n".join(L)


if __name__ == "__main__":
    rep = build_report()
    out = Path(__file__).with_name("shadow_report.md")
    out.write_text(rep, encoding="utf-8")
    print(rep)
    print(f"\n已写入 {out}")
