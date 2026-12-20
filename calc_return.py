# -*- coding: utf-8 -*-
"""收益测算：输入买入日 / 卖出日，按收盘价算收益率或损失率。

取价规则（都在日线上，不用实时价，避免盘中价干扰）：
  买入价 = 买入日当天收盘；买入日非交易日（周末/停牌）→ 取其**后首个交易日**收盘
  卖出价 = 卖出日当天收盘；卖出日非交易日 → 取其**前最近交易日**收盘
  收益率 = 卖出价 / 买入价 − 1

同时给出：
  持有交易日数 / 自然日、期间最高最低收盘、期间最大回撤、年化收益
  买入日模型的弹性区间（低–高、中值）、卖出价是否落在区间内、实际 vs 隐含偏差

用法：
  python3 calc_return.py                                   # 交互式，循环输入
  python3 calc_return.py --code 002378 --buy 2026-11-20 --sell 2026-12-18
  python3 calc_return.py --code all --buy 2026-11-20 --sell 2026-12-18
  python3 calc_return.py ... --save                        # 结果落库 trade_log
"""
import argparse, sqlite3, datetime as dt
from pathlib import Path
import backtest
from model import CONF

DB = Path(__file__).with_name("tungsten.db")
NAMES = {"002378": "章源钨业", "000657": "中钨高新"}


def bars(con, code):
    rows = con.execute(
        "SELECT d, close FROM stock_daily WHERE code=? ORDER BY d", (code,)).fetchall()
    return [(d, float(c)) for d, c in rows]


def pick_buy(rows, day):
    """买入日 → 当天或其后首个交易日。"""
    for bar in rows:
        if bar[0] >= day:
            return bar
    return None


def pick_sell(rows, day):
    """卖出日 → 当天或其前最近交易日。"""
    out = None
    for bar in rows:
        if bar[0] <= day:
            out = bar
        else:
            break
    return out


def band_on(con, spot, code, day, close):
    """买入日当天的双因子弹性区间（与 model.py 同口径）。"""
    p, n1, n2 = backtest.premium_on(con, day)
    rt = backtest.momentum_on(spot, day)
    b1, b2 = CONF["beta"][code]
    bt = CONF["beta_tung"][code]
    lo = close * (1 + b1 * p + bt * rt)
    hi = close * (1 + b2 * p + bt * rt)
    return lo, hi, p, rt, n1, n2


def calc(con, code, buy_day, sell_day):
    """返回一次测算的结果字典；数据不足返回 None。"""
    rows = bars(con, code)
    if not rows:
        return None
    b = pick_buy(rows, buy_day)
    s = pick_sell(rows, sell_day)
    if not b or not s:
        return None
    if s[0] < b[0]:
        return None
    idx_b = rows.index(b)
    idx_s = rows.index(s)
    hold_bars = idx_s - idx_b
    seg = [c for _, c in rows[idx_b:idx_s + 1]]
    ret = s[1] / b[1] - 1

    # 期间最大回撤：从段内高点回落的最大幅度
    peak, mdd = seg[0], 0.0
    for c in seg:
        peak = max(peak, c)
        mdd = min(mdd, c / peak - 1)

    days = (dt.date.fromisoformat(s[0]) - dt.date.fromisoformat(b[0])).days
    annual = (1 + ret) ** (365 / days) - 1 if days > 0 and ret > -1 else None

    spot = backtest.spot_series(con)
    lo, hi, p, rt, n1, n2 = band_on(con, spot, code, b[0], b[1])
    mid = (lo + hi) / 2
    inside = lo <= s[1] <= hi

    return {
        "code": code, "name": NAMES.get(code, code),
        "buy_day_req": buy_day, "sell_day_req": sell_day,
        "buy_d": b[0], "sell_d": s[0],
        "first": rows[0][0], "last": rows[-1][0],
        "buy_px": b[1], "sell_px": s[1], "ret": ret,
        "hold_bars": hold_bars, "days": days, "annual": annual,
        "high": max(seg), "low": min(seg), "mdd": mdd,
        "lo": lo, "hi": hi, "mid": mid,
        "inside": inside, "gap": s[1] / mid - 1,
        "premium": p, "tung_ret": rt, "n1": n1, "n2": n2,
    }


def show(r):
    print(f"\n{r['name']} {r['code']}")
    if r["buy_d"] != r["buy_day_req"]:
        if r["buy_day_req"] < r["first"]:
            print(f"  · 买入日 {r['buy_day_req']} 早于数据起点 {r['first']}，"
                  f"按最早可得交易日 {r['buy_d']} 计算")
        else:
            print(f"  · 买入日 {r['buy_day_req']} 非交易日，取其后首个交易日 {r['buy_d']}")
    if r["sell_d"] != r["sell_day_req"]:
        if r["sell_day_req"] > r["last"]:
            print(f"  · 卖出日 {r['sell_day_req']} 晚于最新数据 {r['last']}，"
                  f"按最新收盘 {r['sell_d']} 计算")
        else:
            print(f"  · 卖出日 {r['sell_day_req']} 非交易日，取其前最近交易日 {r['sell_d']}")
    print(f"  买入 {r['buy_d']} 收盘 {r['buy_px']:.2f}")
    print(f"  卖出 {r['sell_d']} 收盘 {r['sell_px']:.2f}")
    word = "收益率" if r["ret"] >= 0 else "损失率"
    tail = f"，年化 {r['annual']:+.1%}" if (r["annual"] is not None and r["days"] >= 30) else ""
    print(f"  → {word} {r['ret']:+.2%}　（持有 {r['hold_bars']} 个交易日 / "
          f"{r['days']} 自然日{tail}）")
    print(f"  期间最高 {r['high']:.2f}　最低 {r['low']:.2f}　最大回撤 {r['mdd']:.2%}")
    band = f"{r['lo']:.2f}–{r['hi']:.2f}"
    if r["premium"] <= 1e-9:
        band += "（当日无政策溢价，收缩为单点）"
    print(f"  买入日模型区间 {band}　中值 {r['mid']:.2f}"
          f"（政策溢价 {r['premium']:+.1%}，钨价动量 {r['tung_ret']:+.1%}）")
    print(f"  卖出价{'落在' if r['inside'] else '未落在'}买入日模型区间内，"
          f"相对中值 {r['gap']:+.1%}")


def save_trade(con, r):
    con.execute("""CREATE TABLE IF NOT EXISTS trade_log(
        d_buy TEXT, d_sell TEXT, code TEXT, buy_px REAL, sell_px REAL,
        ret REAL, hold_bars INTEGER, mdd REAL, PRIMARY KEY(d_buy, d_sell, code))""")
    con.execute("INSERT OR REPLACE INTO trade_log VALUES(?,?,?,?,?,?,?,?)",
                (r["buy_d"], r["sell_d"], r["code"], round(r["buy_px"], 2),
                 round(r["sell_px"], 2), round(r["ret"], 4),
                 r["hold_bars"], round(r["mdd"], 4)))
    con.commit()


def run(code, buy, sell, save=False):
    con = sqlite3.connect(DB)
    codes = [code] if code != "all" else list(NAMES)
    ok = 0
    for c in codes:
        r = calc(con, c, buy, sell)
        if not r:
            print(f"\n{c}：数据不足或日期不在范围内（买入需早于卖出，且都在日线覆盖区间内）")
            continue
        show(r)
        if save:
            save_trade(con, r)
        ok += 1
    con.close()
    if save and ok:
        print("\n已写入 trade_log")
    return ok


def interactive():
    print("收益测算（按日线收盘价）")
    print("输入格式：代码 买入日期 卖出日期，例如  002378 2026-11-20 2026-12-18")
    print("代码可填 002378 / 000657 / all；输入 q 退出\n")
    while True:
        try:
            line = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if line.lower() in ("q", "quit", "exit", ""):
            break
        parts = line.replace(",", " ").replace("/", "-").split()
        if len(parts) != 3:
            print("格式不对，示例：002378 2026-11-20 2026-12-18")
            continue
        code, buy, sell = parts
        if code not in NAMES and code != "all":
            print("代码只支持 002378 / 000657 / all")
            continue
        try:
            dt.date.fromisoformat(buy); dt.date.fromisoformat(sell)
        except ValueError:
            print("日期请用 2026-11-20 这种格式")
            continue
        run(code, buy, sell)
        print()


def main():
    ap = argparse.ArgumentParser(description="按收盘价测算任意买卖日的收益率")
    ap.add_argument("--code", default=None, help="002378 / 000657 / all")
    ap.add_argument("--buy", default=None, help="买入日期 YYYY-MM-DD")
    ap.add_argument("--sell", default=None, help="卖出日期 YYYY-MM-DD")
    ap.add_argument("--save", action="store_true", help="结果写入 trade_log")
    a = ap.parse_args()
    if not (a.code and a.buy and a.sell):
        interactive()
    else:
        run(a.code, a.buy, a.sell, save=a.save)


if __name__ == "__main__":
    main()
