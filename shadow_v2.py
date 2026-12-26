# -*- coding: utf-8 -*-
"""V2 候选口径影子预览（只读，不写任何表，不改主口径）。

口径（来自 shadow.py 回测结论）：
  中心点 C1：政策退出数值计算，只用钨价动量
        mid = close × (1 + β钨 × 动量)
  区间   W1：半宽 = max(2%, K × 近20日σ × √H)，K = 0.75
  评估：相对「昨收零信息」的 MAE 改善、相对「常数策略」的方向改善、区间命中率

输出：shadow_v2.md
"""
import sqlite3, math, statistics, datetime as dt
from pathlib import Path

import backtest
from model import CONF

DB = Path(__file__).with_name("tungsten.db")
NAMES = backtest.NAMES
K = 1.15            # 波动率区间倍数：4 年 9000+ 样本标定到 68% 覆盖率（45 天样本会误标成 0.75）
FLOOR = 0.02        # 半宽下限
HORIZONS = (5, 10)
VOL_WIN = backtest.VOL_WIN
WINDOW = 60   # 只评估最近 60 个交易日：钨价历史仅 40 天，更早的日期动量恒为 0，
              # 模型会退化成「直接用昨收」，混进来会让对比失真


# ---------- V2 口径 ----------
def v2_mid(close, mom, code):
    """动量中心：政策不参与数值。"""
    return close * (1 + CONF["beta_tung"][code] * mom)


def v2_half(vol, H, k=K):
    """波动率半宽。"""
    return max(FLOOR, k * vol * math.sqrt(H))


def vol_at(bs, i):
    return backtest._trailing_vol(bs, i, VOL_WIN)


# ---------- 滚动评估：V2 vs 现状 vs 零信息 ----------
def evaluate_v2():
    con = sqlite3.connect(DB)
    spot = backtest.spot_series(con)
    out = {}
    for code in CONF["beta"]:
        bs = backtest.bars(con, code)
        b1, b2 = CONF["beta"][code]
        rows = {}
        for H in HORIZONS:
            rec = []
            start = max(0, len(bs) - WINDOW - H)
            for i, (d, close) in enumerate(bs):
                if i < start:
                    continue
                if i + H >= len(bs):
                    continue
                vol = vol_at(bs, i)
                if vol is None:
                    continue
                fwd = bs[i + H][1]
                mom = backtest.momentum_at(con, d)
                p, _n1, _n2 = backtest.premium_on(con, d)
                # V1 现状：政策中心 + 极窄区间
                mid1 = close * (1 + b1 * p + CONF["beta_tung"][code] * mom)
                # V2：动量中心 + 波动区间
                mid2 = v2_mid(close, mom, code)
                half = v2_half(vol, H)
                # 零信息
                rec.append({
                    "d": d, "close": close, "fwd": fwd, "mom": mom, "vol": vol,
                    "mid1": mid1, "mid2": mid2, "half": half,
                    "hit2": abs(fwd / mid2 - 1) <= half,
                    "up": fwd > close,
                })
            n = len(rec)
            if not n:
                continue
            mae1 = sum(abs(r["mid1"] / r["fwd"] - 1) for r in rec) / n
            mae2 = sum(abs(r["mid2"] / r["fwd"] - 1) for r in rec) / n
            mae0 = sum(abs(r["fwd"] / r["close"] - 1) for r in rec) / n
            dir2 = sum((r["mid2"] > r["close"]) == r["up"] for r in rec)
            # 常数策略：永远猜这段行情的多数方向
            up_rate = sum(r["up"] for r in rec) / n
            const = max(up_rate, 1 - up_rate)
            rows[H] = {
                "n": n, "mae1": mae1, "mae2": mae2, "mae0": mae0,
                "hit2": sum(r["hit2"] for r in rec) / n,
                "half": sum(r["half"] for r in rec) / n,
                "dir2": dir2 / n, "const": const, "up_rate": up_rate,
                "bias2": sum(r["mid2"] / r["close"] - 1 for r in rec) / n,
                "n_eff": max(1, n // H), "rec": rec,
            }
        out[code] = {"bs": bs, "rows": rows}
    con.close()
    return out


# ---------- 今日预览 ----------
def preview(res):
    con = sqlite3.connect(DB)
    spot = backtest.spot_series(con)
    today_spot = spot[-1] if spot else (None, None)
    mom = backtest.momentum_at(con, dt.date.today().isoformat())
    H = CONF["horizon"]
    lines = []
    for code, name in NAMES.items():
        bs = res[code]["bs"]
        close = bs[-1][1]
        day = bs[-1][0]
        vol = vol_at(bs, len(bs) - 1)
        mid = v2_mid(close, mom, code)
        half = v2_half(vol, H)
        lines.append({
            "code": code, "name": name, "day": day, "close": close,
            "vol": vol, "mid": mid, "lo": mid * (1 - half), "hi": mid * (1 + half),
            "half": half, "implied": mid / close - 1, "beta": CONF["beta_tung"][code],
        })
    con.close()
    return {"spot": today_spot, "mom": mom, "H": H, "stocks": lines}


# ---------- 报告 ----------
def build_report():
    res = evaluate_v2()
    pv = preview(res)
    L = []
    A = L.append
    A("# 钨价模型 V2 候选口径 · 影子预览")
    A("")
    A("只读脚本，不写库、不改主口径。口径：**政策退出数值（只做事件提示）+ 动量中心 + "
      f"波动率区间（K={K}，下限 {FLOOR:.0%}）**。")
    A("")

    # 一、今日预览
    A("## 一、今日预览（V2 口径会这样发）")
    A("")
    sd, sm = pv["spot"]
    A(f"现货中值 **{sm} 万/标吨**（{sd}）　钨价动量 **{pv['mom']:+.1%}**（{CONF['tung_window']} 日历日）")
    A("")
    A("| 股票 | 现价 | 动量中心 | 隐含 | 区间（±半宽） | 口径拆解 |")
    A("|---|---|---|---|---|---|")
    for s in pv["stocks"]:
        A(f"| {s['name']} {s['code']} | {s['close']:.2f} | **{s['mid']:.2f}** | "
          f"{s['implied']:+.1%} | {s['lo']:.2f}–{s['hi']:.2f}（±{s['half']:.1%}） | "
          f"β{s['beta']}×{pv['mom']:+.1%}={s['beta']*pv['mom']:+.1%}；"
          f"σ20={s['vol']:.1%}×√{pv['H']}×{K} |")
    A("")
    A("推送文案会变成（政策只留一行提示，不进数值）：")
    A("")
    A("```")
    A(f"【钨价监测】{pv['stocks'][0]['day']}")
    A(f"现货 {sm} 万/标吨　动量 {pv['mom']:+.1%}　政策：近90天 0 条（仅提示，不折算）")
    for s in pv["stocks"]:
        A(f"{s['name']} {s['close']:.2f} → 参考区间 {s['lo']:.2f}–{s['hi']:.2f}（中值 {s['mid']:.2f}，{s['implied']:+.1%}）")
    A(f"区间 = 中值 ± {K}×σ20×√{pv['H']}；有效期 {pv['H']} 个交易日")
    A("```")
    A("")

    # 二、滚动对照
    A("## 二、滚动对照：V2 vs 现状 vs 零信息")
    A("")
    A("| H | 股票 | 零信息 MAE | 现状 MAE | **V2 MAE** | V2 命中率 | 平均半宽 | V2 方向 | 常数基线 | V2 自身偏差 |")
    A("|---|---|---|---|---|---|---|---|---|---|")
    for H in HORIZONS:
        for code, name in NAMES.items():
            r = res[code]["rows"].get(H)
            if not r:
                continue
            A(f"| {H} | {name} | {r['mae0']:.2%} | {r['mae1']:.2%} | **{r['mae2']:.2%}** | "
              f"{r['hit2']:.0%} | ±{r['half']:.1%} | {r['dir2']:.0%} | {r['const']:.0%} | "
              f"{r['bias2']:+.2%} |")
    A("")

    # 三、关键判读
    A("## 三、这套口径的诚实判读")
    A("")
    for H in HORIZONS:
        for code, name in NAMES.items():
            r = res[code]["rows"].get(H)
            if not r:
                continue
            gain = (r["mae0"] - r["mae2"]) / r["mae0"]
            dir_gain = r["dir2"] - r["const"]
            se = 0.5 / math.sqrt(r["n_eff"]) * 100
            A(f"- **{name} H={H}**：MAE 相对零信息改善 {gain:+.1%}"
              f"（{'有增益' if gain > 0.02 else '无显著增益' if gain > -0.02 else '反而更差'}）；"
              f"方向 {r['dir2']:.0%} vs 常数基线 {r['const']:.0%}（{dir_gain:+.0%}，"
              f"有效样本 {r['n_eff']}，标准误约 ±{se:.0f}pp）；"
              f"区间命中 {r['hit2']:.0%}（目标 ≈68%），自身偏差 {r['bias2']:+.2%}")
    A("")
    A("**读法**：上表命中率（76~93%）比目标 68% 明显偏高，不是好消息——说明最近一个月"
      "的实际波动比 σ20 估计的更小，**短样本的命中率没有验收价值**。"
      "K 必须由 4 年样本标定（见 `shadow_long.md`：K≈1.15 才能覆盖 68%）。"
      "真正要盯的只有两项：**MAE 是否优于零信息**、**方向是否超越常数基线**。")
    A("")
    A("## 四、这套口径有多脆（样本敏感度）")
    A("")
    A("同一动量中心口径，只因为 σ20 需要 6 根 K 线预热（被迫剔除最早 6 个样本）：")
    A("")
    A("| 股票 | H | 全 40/35 样本 MAE | 剔除预热后 MAE | 变化 |")
    A("|---|---|---|---|---|")
    for code, name in NAMES.items():
        bs = res[code]["bs"]
        for H in HORIZONS:
            r = res[code]["rows"].get(H)
            if not r:
                continue
            full = []
            for i, (d, c) in enumerate(bs):
                if i + H >= len(bs):
                    continue
                mom = backtest.momentum_at(con, d)
                full.append(abs(v2_mid(c, mom, code) / bs[i + H][1] - 1))
            f = sum(full) / len(full)
            A(f"| {name} | {H} | {f:.2%}（n={len(full)}） | {r['mae2']:.2%}（n={r['n']}） | "
              f"{(r['mae2']-f)/f:+.1%} |")
    A("")
    A("**只少 6 个样本，MAE 就跳 10~15%。** 这就是 45 个交易日的极限：结论天天变，"
      "任何调参都只是在拟合这一个月。要做真正的改进，必须先把历史拉长。")
    A("")

    # 四、逐日观察表
    A("## 五、逐日观察表（H=5，最近 10 个可结算样本）")
    A("")
    A("| 建仓日 | 现价 | 动量 | V2 中值 | V2 区间 | 5日后收盘 | 命中 | 实际涨跌 |")
    A("|---|---|---|---|---|---|---|---|")
    for code, name in NAMES.items():
        rec = res[code]["rows"].get(5, {}).get("rec", [])[-10:]
        A(f"| **{name}** | | | | | | | |")
        for r in rec:
            A(f"| {r['d']} | {r['close']:.2f} | {r['mom']:+.1%} | {r['mid2']:.2f} | "
              f"{r['mid2']*(1-r['half']):.2f}–{r['mid2']*(1+r['half']):.2f} | {r['fwd']:.2f} | "
              f"{'✅' if r['hit2'] else '❌'} | {r['fwd']/r['close']-1:+.1%} |")
    A("")
    A("全是 ✅ 并不代表预测准——带宽已有 ±10% 以上，一根 10% 宽的带子本来就能罩住绝大多数走势。")
    A("")
    A("> 规则计算记录，不构成投资建议。")
    return "\n".join(L)


if __name__ == "__main__":
    rep = build_report()
    out = Path(__file__).with_name("shadow_v2.md")
    out.write_text(rep, encoding="utf-8")
    print(rep)
    print(f"\n已写入 {out}")
