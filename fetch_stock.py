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
CODES = [("sz002378", "002378", "章源钨业"), ("sz000657", "000657", "中钨高新")]
DAYS = 40          # 多取几天，保证有 20 个交易日以上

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
