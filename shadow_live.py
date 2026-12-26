# -*- coding: utf-8 -*-
"""前瞻影子测试：每天同时记录「含政策(C)」和「去政策(A)」两套预测，
到期后用同一批交易日比较谁更准。

为什么必须前瞻：A/C 的差别只有政策项，而政策项在过去 211 个政策日上
只值 +0.15~0.55pp 的 MAE——这个量级完全被样本内挑选污染了。
只有「当天记下来、不许回改、到期结算」才能判。

用法：
    python shadow_live.py --log       # 记录今天（幂等，重复跑不会重复记）
    python shadow_live.py --report    # 出对比表（H=5 / H=10 分批结算）
    python shadow_live.py --start 2026-12-24   # 设定起算日（默认首次记录日）
"""
import sys, math, sqlite3, datetime as dt
from pathlib import Path

import backtest, model

DB = Path(__file__).with_name("tungsten.db")
HORIZONS = (5, 10)
K = 1.15          # 与自适应区间同一标定，保证 A/C 只在“政策项”上不同


def init(con):
    con.execute("""CREATE TABLE IF NOT EXISTS shadow_pred(
        d TEXT, code TEXT, variant TEXT,
        close REAL, prem REAL, rt REAL, sigma REAL,
        mid REAL, lo REAL, hi REAL,
        PRIMARY KEY(d, code, variant))""")
    con.execute("""CREATE TABLE IF NOT EXISTS shadow_meta(
        k TEXT PRIMARY KEY, v TEXT)""")
    con.commit()


def log_today(con=None, day=None):
    """记录当日两套预测。幂等：同一天重跑只覆盖，不重复。"""
    own = con is None
    con = con or sqlite3.connect(DB)
    init(con)
    day = day or dt.date.today().isoformat()
    n = 0
    for code in model.CONF["beta"]:
        bs = backtest.bars(con, code)
        if not bs:
            continue
        # 当天（或最近的）收盘
        row = con.execute(
            "SELECT d, close FROM stock_daily WHERE code=? AND d<=? ORDER BY d DESC LIMIT 1",
            (code, day)).fetchone()
        if not row:
            continue
        d0, close = row
        idx = [i for i, (x, _) in enumerate(bs) if x == d0]
        if not idx:
            continue
        prem, _n1, _n2 = backtest.premium_on(con, d0)
        rt = backtest.momentum_at(con, d0)
        sig = backtest._trailing_vol(bs, idx[0], backtest.VOL_WIN) or 0.0
        b1, b2 = model.CONF["beta"][code]
        bt = model.CONF["beta_tung"][code]
        shift = bt * rt
        for variant, p in (("C", prem), ("A", 0.0)):
            lo = close * (1 + b1 * p + shift)
            hi = close * (1 + b2 * p + shift)
            con.execute("""INSERT OR REPLACE INTO shadow_pred
                (d,code,variant,close,prem,rt,sigma,mid,lo,hi) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (d0, code, variant, close, prem, rt, sig, (lo + hi) / 2, lo, hi))
            n += 1
    con.execute("INSERT OR IGNORE INTO shadow_meta VALUES('start', ?)", (day,))
    con.commit()
    if own:
        con.close()
    return n


def _settle(con, code, H):
    """取已到期样本：prediction 日期后第 H 个交易日收盘。"""
    bs = backtest.bars(con, code)
    pos = {d: i for i, (d, _) in enumerate(bs)}
    rows = con.execute(
        "SELECT d, variant, close, prem, rt, sigma, mid, lo, hi FROM shadow_pred WHERE code=?",
        (code,)).fetchall()
    out = []
    for d, v, close, prem, rt, sig, mid, lo, hi in rows:
        i = pos.get(d)
        if i is None or i + H >= len(bs):
            continue
        fwd = bs[i + H][1]
        w = max(K * (sig or 0) * math.sqrt(H), 0.02)   # 统一用波动宽度，排除宽度差干扰
        out.append({"d": d, "v": v, "mid": mid, "lo": lo, "hi": hi,
                    "fwd": fwd, "close": close,
                    "mae": abs(mid / fwd - 1),
                    "cov_vol": abs(fwd / mid - 1) <= w,
                    "cov_native": lo <= fwd <= hi})
    return out


def report(con=None):
    own = con is None
    con = con or sqlite3.connect(DB)
    init(con)
    start = con.execute("SELECT v FROM shadow_meta WHERE k='start'").fetchone()
    start = start[0] if start else None
    lines = []
    days = con.execute("SELECT COUNT(DISTINCT d) FROM shadow_pred").fetchone()[0]
    lines.append(f"起算日 {start}　已记录 {days} 个交易日")
    for H in HORIZONS:
        lines.append(f"\n【H={H} 交易日】")
        lines.append(f"{'股票':6}{'口径':6}{'n':>4}{'MAE':>8}{'覆盖(波动)':>11}{'覆盖(原生)':>11}")
        for code, name in (("002378", "章源"), ("000657", "中钨")):
            s = _settle(con, code, H)
            for v, label in (("C", "含政策"), ("A", "去政策")):
                sub = [x for x in s if x["v"] == v]
                if not sub:
                    lines.append(f"{name:6}{label:6}{0:>4}     —          —          —")
                    continue
                n = len(sub)
                mae = sum(x["mae"] for x in sub) / n
                cv = sum(x["cov_vol"] for x in sub) / n
                cn = sum(x["cov_native"] for x in sub) / n
                lines.append(f"{name:6}{label:6}{n:>4}{mae:>7.2%}{cv:>11.0%}{cn:>11.0%}")
    lines.append("\n判定口径：同一批日子、同一波动宽度下比 MAE 与覆盖率；")
    lines.append("样本 <10 个时只当记录，不下结论。")
    if own:
        con.close()
    return "\n".join(lines)


def start_scheduler(hour=15, minute=55):
    """在常驻进程里挂一个每天跑一次的后台线程（周一至周五）。"""
    import threading, time

    def loop():
        while True:
            now = dt.datetime.now()
            target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if target <= now:
                target += dt.timedelta(days=1)
            time.sleep(max(30, (target - now).total_seconds()))
            if dt.date.today().weekday() >= 5:      # 周末不跑
                continue
            try:
                import run_all
                run_all.main()                      # 抓数 → 估值 → 回测 → 看板
                con = sqlite3.connect(DB)
                print(f"[shadow] 已记录 {log_today(con)} 条")
                con.close()
            except Exception as e:
                print("[shadow] 日跑失败:", type(e).__name__, e)

    t = threading.Thread(target=loop, name="shadow-scheduler", daemon=True)
    t.start()
    return t


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else "--report"
    con = sqlite3.connect(DB)
    if arg == "--log":
        print("已记录", log_today(con), "条预测")
    elif arg == "--start":
        init(con)
        con.execute("INSERT OR REPLACE INTO shadow_meta VALUES('start', ?)", (sys.argv[2],))
        con.commit()
        print("起算日设为", sys.argv[2])
    else:
        print(report(con))
    con.close()


if __name__ == "__main__":
    main()
