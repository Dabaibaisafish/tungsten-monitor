# -*- coding: utf-8 -*-
"""政策联动估值：一级政策出现 → 上调基准钨价一档 → 重算政策弹性区间。

逻辑：
  政策溢价 = 1 + (一级政策数×bump1 + 二级政策数×bump2)，上限 cap
  有效钨价 = 现货中值 × 政策溢价
  弹性区间 = 现价 × [1 + β_低 ×(溢价-1), 1 + β_高 ×(溢价-1)]
"""
import sqlite3, datetime as dt
import requests
from pathlib import Path

DB = Path(__file__).with_name("tungsten.db")

CONF = {
    "window": 90,          # 只统计最近 90 天内的政策
    "bump1": 0.03,         # 每出现 1 条一级政策，基准钨价上移 3%
    "bump2": 0.005,        # 二级政策 0.5%
    "cap": 0.12,           # 累计上限 12%
    "beta": {"002378": (1.5, 2.5), "000657": (0.8, 1.5)},
}

def quotes():
    """新浪行情，返回 {code: 最新价}。失败返回 {}。"""
    try:
        r = requests.get("https://hq.sinajs.cn/list=sz002378,sz000657",
                         headers={"Referer": "https://finance.sina.com.cn",
                                  "User-Agent": "Mozilla/5.0 Chrome/120"},
                         timeout=10)
        r.encoding = "gbk"
        out = {}
        for line in r.text.strip().split("\n"):
            if "=" not in line: continue
            code = line.split("=")[0].split("_")[-1].replace("sz", "").replace("sh", "")
            body = line.split('"')[1].split(",")
            if len(body) > 3:
                out[code] = float(body[3]) if float(body[3]) else float(body[2])
        return out
    except Exception:
        return {}

def last_price(con, code):
    """行情接口失败时回退到库里最后一次成功抓到的价，避免整段显示空白。"""
    try:
        con.execute("""CREATE TABLE IF NOT EXISTS stock(d TEXT, code TEXT, price REAL,
                       PRIMARY KEY(d,code))""")
        r = con.execute("SELECT price FROM stock WHERE code=? ORDER BY d DESC LIMIT 1",
                        (code,)).fetchone()
        return r[0] if r else None
    except Exception:
        return None

def save_price(con, code, px, day=None):
    day = day or dt.date.today().isoformat()
    con.execute("""CREATE TABLE IF NOT EXISTS stock(d TEXT, code TEXT, price REAL,
                   PRIMARY KEY(d,code))""")
    con.execute("INSERT OR REPLACE INTO stock VALUES(?,?,?)", (day, code, px))
    con.commit()

def premium(con=None, window=None, today=None):
    con = con or sqlite3.connect(DB)
    window = window or CONF["window"]
    today = today or dt.date.today()
    since = (today - dt.timedelta(days=window)).isoformat()
    n1, n2 = con.execute(
        "SELECT SUM(level=1), SUM(level=2) FROM policy WHERE d>=?", (since,)).fetchone()
    n1, n2 = n1 or 0, n2 or 0
    p = min(CONF["cap"], n1 * CONF["bump1"] + n2 * CONF["bump2"])
    return 1 + p, n1, n2

def compute():
    con = sqlite3.connect(DB)
    row = con.execute("""SELECT low,high,mid FROM price WHERE item='钨精矿55%'
                         ORDER BY d DESC LIMIT 1""").fetchone()
    spot = row[2] if row else 0
    prem, n1, n2 = premium(con)
    eff = spot * prem
    q = quotes()
    res = {"spot": spot, "premium": prem, "n1": n1, "n2": n2,
           "eff_price": round(eff, 2), "stocks": []}
    names = {"002378": "章源钨业", "000657": "中钨高新"}
    for code, (b1, b2) in CONF["beta"].items():
        px = q.get(code)
        if px:
            save_price(con, code, px)
        else:
            px = last_price(con, code)
        if not px or not spot:
            continue
        lo = px * (1 + b1 * (prem - 1))
        hi = px * (1 + b2 * (prem - 1))
        res["stocks"].append({"code": code, "name": names[code], "price": px,
                              "lo": round(lo, 2), "hi": round(hi, 2),
                              "mid": round((lo + hi) / 2, 2)})
    con.close()
    return res

if __name__ == "__main__":
    r = compute()
    print(f"现货中值 {r['spot']} 万/标吨　政策：一级{r['n1']}条 二级{r['n2']}条　溢价 {r['premium']-1:+.1%}")
    print(f"有效钨价 {r['eff_price']} 万/标吨")
    for s in r["stocks"]:
        print(f"  {s['name']}({s['code']}) 现价 {s['price']:.2f} → 弹性区间 {s['lo']:.2f} ~ {s['hi']:.2f}（中值 {s['mid']:.2f}）")
