# -*- coding: utf-8 -*-
"""银行股预测口径：只用能稳定拿到的价格类因子，全部在 4 年数据上检验。

为什么不用钨价那一套：钨精矿价格、钨出口管制与银行盈利没有因果关系，
把 β_tung 套上去只是把「钨价涨跌」换了个名字印在银行上。

候选因子（都能从新浪日线直接算，无新增依赖）：
  mom20 / mom60   自身动量
  rel20 / rel60   相对沪深300 的超额动量
  dd60            距 60 日高点的回撤，负值表示回调
判定标准（先定死，防止事后挑参数）：
  1) 方向命中率要显著高于「当日该股上涨的基础概率」，而不是高于 50%
  2) 两个股票、H=5/10/20 上符号方向一致
  3) 若都不满足，就诚实输出「没有可用方向因子」，只给波动率区间
"""
import sqlite3, statistics, datetime as dt
from pathlib import Path

DB = Path(__file__).with_name("tungsten.db")
BANKS = {"601398": "工商银行", "601288": "农业银行"}
BENCH = "000300"
SIGNALS = ("mom20", "mom60", "rel20", "rel60", "dd60")
HORIZONS = (5, 10, 20)


def series(con, code):
    return [(d, float(c)) for d, c in
            con.execute("SELECT d, close FROM stock_daily WHERE code=? ORDER BY d", (code,))]


def build(con, code):
    """返回 [(day, close, {signal: value})]，只保留因子都可算的日子。"""
    px = series(con, code)
    bm = dict(series(con, BENCH))
    out = []
    closes = [c for _, c in px]
    for i, (d, c) in enumerate(px):
        if i < 60:
            continue
        b_now = bm.get(d)
        b_20 = bm.get(px[i - 20][0]) if i >= 20 else None
        b_60 = bm.get(px[i - 60][0])
        if not (b_now and b_20 and b_60):
            continue
        mom20 = closes[i] / closes[i - 20] - 1
        mom60 = closes[i] / closes[i - 60] - 1
        rel20 = mom20 - (b_now / b_20 - 1)
        rel60 = mom60 - (b_now / b_60 - 1)
        dd60 = closes[i] / max(closes[i - 59:i + 1]) - 1
        out.append((d, c, {"mom20": mom20, "mom60": mom60,
                           "rel20": rel20, "rel60": rel60, "dd60": dd60}))
    return out


def evaluate(con, code, H):
    rows = build(con, code)
    px = series(con, code)
    pos = {d: i for i, (d, _) in enumerate(px)}
    rec = []
    for d, c, sg in rows:
        i = pos[d]
        if i + H >= len(px):
            continue
        fwd = px[i + H][1]
        rec.append((sg, fwd / c - 1))
    if not rec:
        return None
    n = len(rec)
    up = sum(1 for _, r in rec if r > 0) / n          # 永远猜涨的基础概率
    res = {"n": n, "up": up}
    for s in SIGNALS:
        hit = sum(1 for sg, r in rec if (sg[s] > 0) == (r > 0)) / n
        # 只用信号非零的样本，避免把“平”算成猜跌
        nz = [(sg[s], r) for sg, r in rec if abs(sg[s]) > 1e-12]
        hit_nz = (sum(1 for v, r in nz if (v > 0) == (r > 0)) / len(nz)) if nz else None
        res[s] = {"hit": hit, "hit_nz": hit_nz, "nz": len(nz)}
    return res


def main():
    con = sqlite3.connect(DB)
    print(f"{'股票':6}{'H':>3}{'n':>5}{'上涨基础':>9}"
          + "".join(f"{s:>16}" for s in SIGNALS))
    for code, name in BANKS.items():
        for H in HORIZONS:
            r = evaluate(con, code, H)
            if not r:
                continue
            cells = []
            for s in SIGNALS:
                v = r[s]
                cells.append(f"{v['hit']:>7.1%}/{v['hit_nz']:>7.1%}"
                             if v["hit_nz"] is not None else f"{'—':>16}")
            print(f"{name:6}{H:>3}{r['n']:>5}{r['up']:>9.1%}" + "".join(cells))
    print("\n格式 = 全样本命中率/信号非零样本命中率；对照列「上涨基础」是永远猜涨的命中率。")
    con.close()


if __name__ == "__main__":
    main()
