# -*- coding: utf-8 -*-
"""股价日线：近 N 个交易日收盘价 + 今日实时价，写入 stock_daily 表。

数据源：
  日线  https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData
  今日  https://hq.sinajs.cn/list=sz002378,sz000657   （需 Referer，GBK）
"""
import json, sqlite3, datetime as dt
import requests
from pathlib import Path

DB = Path(__file__).with_name("tungsten.db")
HDR = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120",
       "Referer": "https://finance.sina.com.cn"}
CODES = [("sz002378", "002378", "章源钨业"), ("sz000657", "000657", "中钨高新"),
         # 2026-12-24 新增：银行股。与钨价无因果关系，只取行情，供看板单独一节展示。
         ("sh601398", "601398", "工商银行"), ("sh601288", "601288", "农业银行"),
         # 沪深300：只作银行股的相对强弱基准，不当作个股展示
         ("sh000300", "000300", "沪深300"),
         # 国债ETF：利率方向代理（债价与收益率反向），不取收益率水平，不画趋势图
         ("sh511260", "511260", "十年国债ETF"),
         ("sh511010", "511010", "五年国债ETF")]
DAYS = 1023        # 新浪接口上限约 1023 根日线（约 4 年）
# 为什么取满 4 年：45 个交易日的有效独立样本只有 2~6 个，任何指标都无法与运气区分；
# 拉满后 H=10 的有效独立样本约 100，回测结论才有统计意义。

def init(db=DB):
    con = sqlite3.connect(db)
    con.execute("""CREATE TABLE IF NOT EXISTS stock_daily(
        d TEXT, code TEXT, close REAL, high REAL, low REAL, vol REAL,
        PRIMARY KEY(d, code))""")
    con.commit(); return con

def kline(sym):
    u = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
         f"CN_MarketData.getKLineData?symbol={sym}&scale=240&ma=no&datalen={DAYS}")
    r = requests.get(u, headers=HDR, timeout=20)
    r.encoding = "utf-8"
    return json.loads(r.text)

def realtime():
    r = requests.get("https://hq.sinajs.cn/list=" + ",".join(c[0] for c in CODES),
                     headers=HDR, timeout=15)
    r.encoding = "gbk"
    out = {}
    for line in r.text.strip().split("\n"):
        if "=" not in line:
            continue
        sym = line.split("=")[0].split("_")[-1]
        body = line.split('"')[1].split(",")
        if len(body) > 3:
            px = float(body[3]) or float(body[2])
            out[sym] = (px, body[30] if len(body) > 30 else "")
    return out


def _fore_adjust(rows):
    """前复权修正。

    沪深主板日涨跌幅限制 ±10%，因此新新浪原始日线里单日 |涨跌| > 11% 只可能是
    除权除息（送转/分红）造成的价格断层，不是真实跌幅。若不修正，会凭空造出
    -25% 的假收益，把 20 日波动率抬高 3 倍以上，区间和方向全部失真。
    做法：把断层日之前的所有价格乘以 当日收/前收（<1），得到连续可比序列。
    """
    closes = [float(k["close"]) for k in rows]
    factor = [1.0] * len(rows)
    events = []
    for i in range(1, len(rows)):
        r = closes[i] / closes[i - 1] - 1
        if abs(r) > 0.11:
            # 前复权：把断层之前的历史价格缩到当前价位口径 → 系数 = 当日收/前收（<1）
            f = closes[i] / closes[i - 1]
            for j in range(i):
                factor[j] *= f
            events.append((rows[i]["day"], r, f))
    out = []
    for k, fa in zip(rows, factor):
        nk = dict(k)
        for key in ("close", "high", "low"):
            nk[key] = float(k[key]) * fa
        out.append(nk)
    return out, events


def collect():
    con = init()
    n = 0
    rt = {}
    try:
        rt = realtime()
    except Exception as e:
        print("  实时价跳过:", type(e).__name__)
    for sym, code, name in CODES:
        try:
            rows = kline(sym)
        except Exception as e:
            print(f"  {name} 日线失败: {type(e).__name__}")
            continue
        rows, ev = _fore_adjust(rows)
        for d, r, f in ev:
            print(f"  {name} 前复权：{d} 原始跳变 {r:+.1%} → 系数 {f:.4f}")
        # 整段重写，避免旧的不复权行残留
        con.execute("DELETE FROM stock_daily WHERE code=?", (code,))
        for k in rows:
            con.execute("INSERT OR REPLACE INTO stock_daily VALUES(?,?,?,?,?,?)",
                        (k["day"], code, float(k["close"]), float(k["high"]),
                         float(k["low"]), float(k.get("volume", 0))))
            n += 1
        # 今日实时价覆盖当天（盘中运行时 K 线当天可能缺失或滞后）
        if sym in rt and rt[sym][1]:
            con.execute("INSERT OR REPLACE INTO stock_daily VALUES(?,?,?,?,?,?)",
                        (rt[sym][1], code, rt[sym][0], rt[sym][0], rt[sym][0], 0))
        cnt, lo, hi = con.execute(
            "SELECT COUNT(*), MIN(close), MAX(close) FROM stock_daily WHERE code=?", (code,)).fetchone()
        last = con.execute("SELECT d, close FROM stock_daily WHERE code=? ORDER BY d DESC LIMIT 1",
                           (code,)).fetchone()
        print(f"  {name} {code}: {cnt} 个交易日，区间 {lo:.2f}~{hi:.2f}，最新 {last[1]:.2f}（{last[0]}）")
    con.commit(); con.close()
    return n

if __name__ == "__main__":
    print("股价", collect(), "条")
