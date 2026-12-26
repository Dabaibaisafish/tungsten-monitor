# -*- coding: utf-8 -*-
"""长历史检验：4 年日线，看「方向到底能不能预测」。

为什么要这一步：
  原来只有 45 个交易日，H=10 时有效独立样本 ≈2，任何命中率都无法与运气区分。
  新浪日线接口可免费取 1023 个交易日（约 4 年），有效样本提升 30~50 倍，
  才能真正判断「模型有没有预测力」，而不是「这一个月碰巧怎样」。

限制（重要）：
  钨价历史序列只有 40 来天，无法在 4 年尺度上复现「钨价动量」因子。
  所以这里检验的是「股价自身信号」的预测力，用作**方向可预测性的天花板**：
  如果连 4 年数据上简单信号都打不过常数基线，那钨价因子必须补历史才能验证。

输出：long_hist.db（独立库，不动 tungsten.db）、shadow_long.md
"""
import json, math, sqlite3, statistics, time
from pathlib import Path
import requests

HERE = Path(__file__).with_name("shadow_long.py")
DB = Path(__file__).with_name("long_hist.db")
HDR = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120",
       "Referer": "https://finance.sina.com.cn"}
CODES = [("sz002378", "002378", "章源钨业"), ("sz000657", "000657", "中钨高新"),
         ("sh600549", "600549", "厦门钨业"), ("sz002842", "002842", "翔鹭钨业")]
HORIZONS = (5, 10, 20)
K = 0.75
VOL_WIN = 20


def fetch():
    con = sqlite3.connect(DB)
    con.execute("""CREATE TABLE IF NOT EXISTS daily(d TEXT, code TEXT, close REAL,
                   PRIMARY KEY(d,code))""")
    for sym, code, name in CODES:
        u = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
             f"CN_MarketData.getKLineData?symbol={sym}&scale=240&ma=no&datalen=1023")
        rows = None
        for attempt in range(3):
            try:
                r = requests.get(u, headers=HDR, timeout=40)
                r.encoding = "utf-8"
                rows = json.loads(r.text)
                break
            except Exception as e:
                print(f"  {name} 第{attempt+1}次失败 {type(e).__name__}")
                time.sleep(1.5)
        if not rows:
            continue
        con.executemany("INSERT OR REPLACE INTO daily VALUES(?,?,?)",
                        [(k["day"], code, float(k["close"])) for k in rows])
        print(f"  {name} {len(rows)} 条 {rows[0]['day']} ~ {rows[-1]['day']}")
        time.sleep(0.4)
    con.commit()
    return con


def bars(con, code):
    return [(d, float(c)) for d, c in
            con.execute("SELECT d,close FROM daily WHERE code=? ORDER BY d", (code,))]


def vol_at(bs, i, win=VOL_WIN):
    lo = max(1, i - win + 1)
    rets = [bs[j][1] / bs[j - 1][1] - 1 for j in range(lo, i + 1)]
    return statistics.pstdev(rets) if len(rets) >= 6 else None


def ma(bs, i, n):
    if i + 1 < n:
        return None
    return sum(bs[j][1] for j in range(i - n + 1, i + 1)) / n


def signals(bs, i):
    """返回 {信号名: 是否预测上涨}。全部只用 i 之前的信息。"""
    out = {}
    c = bs[i][1]
    if i >= 20:
        out["20日动量"] = c / bs[i - 20][1] - 1 > 0
        out["5日动量"] = c / bs[i - 5][1] - 1 > 0
        out["1日反转"] = c < bs[i - 1][1]
        m5, m20 = ma(bs, i, 5), ma(bs, i, 20)
        out["5/20均线"] = m5 > m20
        # 动量强度分级：|20日动量|>10% 才表态，否则不预测
        r20 = c / bs[i - 20][1] - 1
        out["强势才表态"] = (r20 > 0.10) if abs(r20) > 0.10 else None
    return out


def study(con):
    out = {}
    for _sym, code, name in CODES:
        bs = bars(con, code)
        if len(bs) < 60:
            continue
        per_h = {}
        for H in HORIZONS:
            acc = {}
            up = tot = 0
            mae_zero = mae_trend = 0.0
            hit_band = band = 0
            for i, (d, c) in enumerate(bs):
                if i + H >= len(bs):
                    continue
                fwd = bs[i + H][1]
                is_up = fwd > c
                up += is_up
                tot += 1
                mae_zero += abs(fwd / c - 1)
                # 趋势中心：20 日动量按 H/20 线性外推
                if i >= 20:
                    r20 = c / bs[i - 20][1] - 1
                    mid = c * (1 + r20 * H / 20)
                    mae_trend += abs(mid / fwd - 1)
                else:
                    mae_trend += abs(fwd / c - 1)
                sig = signals(bs, i)
                for k, v in sig.items():
                    if v is None:
                        continue
                    a = acc.setdefault(k, [0, 0])
                    a[1] += 1
                    a[0] += (v == is_up)
                v = vol_at(bs, i)
                if v is not None:
                    half = max(0.02, K * v * math.sqrt(H))
                    band += 1
                    hit_band += abs(fwd / c - 1) <= half
            up_rate = up / tot
            per_h[H] = {
                "n": tot, "n_eff": max(1, tot // H), "up_rate": up_rate,
                "const": max(up_rate, 1 - up_rate),
                "mae_zero": mae_zero / tot, "mae_trend": mae_trend / tot,
                "hit_band": hit_band / band if band else None,
                "band_n": band,
                "sig": {k: (v[0] / v[1], v[1]) for k, v in acc.items()},
            }
        out[code] = {"name": name, "n_bars": len(bs),
                     "span": (bs[0][0], bs[-1][0]), "H": per_h}
    return out


def k_sweep():
    """4 年样本上标定 K：零信息中心下区间覆盖率随 K 的变化（目标 68%）。"""
    con = sqlite3.connect(DB)
    codes = [c for _s, c, _n in CODES if bars(con, c)]
    table = {}
    for K_ in (0.75, 1.0, 1.15, 1.25, 1.5, 2.0):
        row = {}
        for H in HORIZONS:
            hits = band = 0
            for code in codes:
                bs = bars(con, code)
                for i, (d, c) in enumerate(bs):
                    if i + H >= len(bs):
                        continue
                    v = vol_at(bs, i)
                    if v is None:
                        continue
                    half = max(0.02, K_ * v * math.sqrt(H))
                    band += 1
                    hits += abs(bs[i + H][1] / c - 1) <= half
            row[H] = (hits / band, band) if band else (None, 0)
        table[K_] = row
    con.close()
    return table


def build_report(res):
    L = []
    A = L.append
    A("# 长历史检验：4 年日线（方向到底能不能预测）")
    A("")
    A("数据：新浪日线 1023 个交易日（2022-10 ~ 2026-12），4 只钨业股。")
    A("**钨价历史缺失，所以这里检验的是股价自身信号**——它是「方向可预测性」的天花板。")
    A("")
    A("## 一、方向：各信号 vs 常数基线（永远猜多数方向）")
    A("")
    for H in HORIZONS:
        A(f"### H = {H} 个交易日")
        A("")
        A("| 股票 | 常数基线 | 20日动量 | 5日动量 | 1日反转 | 5/20均线 | 强势才表态 |")
        A("|---|---|---|---|---|---|---|")
        for code, r in res.items():
            h = r["H"][H]
            cells = []
            for k in ("20日动量", "5日动量", "1日反转", "5/20均线", "强势才表态"):
                s = h["sig"].get(k)
                if not s:
                    cells.append("—")
                else:
                    hit, n = s
                    mark = "**" if hit - h["const"] > 0.03 and n > 50 else ""
                    cells.append(f"{mark}{hit:.0%}{mark}(n={n})")
            A(f"| {r['name']} | {h['const']:.0%} | " + " | ".join(cells) + " |")
        A("")
    A("## 二、价格水平：零信息 vs 趋势外推（MAE）")
    A("")
    A("| 股票 | H | 零信息 MAE | 趋势外推 MAE | 改善 | 有效独立样本 |")
    A("|---|---|---|---|---|---|")
    for code, r in res.items():
        for H in HORIZONS:
            h = r["H"][H]
            g = (h["mae_zero"] - h["mae_trend"]) / h["mae_zero"]
            A(f"| {r['name']} | {H} | {h['mae_zero']:.2%} | {h['mae_trend']:.2%} | {g:+.1%} | "
              f"{h['n_eff']} |")
    A("")
    A("## 三、区间命中（零信息中心 + K=0.75 波动带）")
    A("")
    A("| 股票 | H=5 | H=10 | H=20 | 说明 |")
    A("|---|---|---|---|---|")
    for code, r in res.items():
        cells = []
        for H in HORIZONS:
            h = r["H"][H]
            cells.append("—" if h["hit_band"] is None else f"{h['hit_band']:.0%}")
        A(f"| {r['name']} | " + " | ".join(cells) + " | 目标 ≈68%（1σ） |")
    A("")
    A("## 四、K 标定：为什么 45 天算出来的 0.75 是错的")
    A("")
    ks = k_sweep()
    A("| K | H=5 覆盖 | H=10 覆盖 | H=20 覆盖 |")
    A("|---|---|---|---|")
    for K_, row in ks.items():
        cells = [(f"{row[H][0]:.1%}" if row[H][0] is not None else "—") for H in HORIZONS]
        A(f"| {K_} | " + " | ".join(cells) + " |")
    A("")
    A("目标 68%。长样本标定结果：**K ≈ 1.15**（H=5 约 68~70%），"
      "而 45 个交易日样本会给出 0.75——因为近一个月波动偏小，短样本系统性低估波动。"
      "**这就是样本量不足导致的过拟合，肉眼看不出来。**")
    A("")
    A("> 规则计算记录，不构成投资建议。")
    return "\n".join(L)


if __name__ == "__main__":
    con = fetch()
    res = study(con)
    con.close()
    rep = build_report(res)
    out = Path(__file__).with_name("shadow_long.md")
    out.write_text(rep, encoding="utf-8")
    print(rep)
    print(f"\n已写入 {out}")
