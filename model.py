# -*- coding: utf-8 -*-
"""双因子估值：政策溢价 + 钨价动量，共同折算股票弹性区间。

逻辑：
  政策溢价 = 1 + (一级政策数×bump1 + 二级政策数×bump2)，上限 cap
  钨价动量 = 最新现货中值 / window 日前最近中值 - 1
  有效钨价 = 现货中值 × 政策溢价
  弹性区间 = 现价 × [1 + β政策低×(溢价-1) + β钨×动量,
                      1 + β政策高×(溢价-1) + β钨×动量]
"""
import sqlite3, datetime as dt
import requests
from pathlib import Path

DB = Path(__file__).with_name("tungsten.db")

CONF = {
    "window": 90,          # 政策统计窗口（天）
    "bump1": 0.03,         # 每出现 1 条一级政策，政策溢价 +3%
    "bump2": 0.005,        # 二级政策 +0.5%
    "cap": 0.12,           # 政策溢价累计上限 12%
    "beta": {"002378": (1.5, 2.5), "000657": (0.8, 1.5)},      # 政策弹性（低/高）
    "beta_tung": {"002378": 0.8, "000657": 0.5},                # 钨价动量弹性（初值，待回测校准）
    "tung_window": 10,     # 钨价动量回看窗口（日历日）
    "horizon": 10,         # 弹性区间参考有效期（交易日）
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

def tung_momentum(con, day=None, window=None):
    """截至 day 的钨价动量：最新中值 / window 日前最近中值 - 1。

    历史不足时退回首条；只有一条观测则返回 0。day 为 YYYY-MM-DD 字符串。
    """
    window = window or CONF["tung_window"]
    day = day or dt.date.today().isoformat()
    rows = con.execute(
        "SELECT d, mid FROM price WHERE item='钨精矿55%' AND d<=? ORDER BY d",
        (day,)).fetchall()
    if len(rows) < 2:
        return 0.0
    latest = rows[-1][1]
    cutoff = (dt.date.fromisoformat(day) - dt.timedelta(days=window)).isoformat()
    past = [m for d, m in rows if d <= cutoff]
    base = past[-1] if past else rows[0][1]
    return latest / base - 1 if base else 0.0


def compute():
    con = sqlite3.connect(DB)
    row = con.execute("""SELECT low,high,mid FROM price WHERE item='钨精矿55%'
                         ORDER BY d DESC LIMIT 1""").fetchone()
    spot = row[2] if row else 0
    prem, n1, n2 = premium(con)
    eff = spot * prem
    rt = tung_momentum(con)
    q = quotes()
    res = {"spot": spot, "premium": prem, "n1": n1, "n2": n2,
           "tung_ret": round(rt, 4), "eff_price": round(eff, 2), "stocks": []}
    names = {"002378": "章源钨业", "000657": "中钨高新"}
    for code, (b1, b2) in CONF["beta"].items():
        px = q.get(code)
        if px:
            save_price(con, code, px)
        else:
            px = last_price(con, code)
        if not px or not spot:
            continue
        # 昨收：stock_daily 最近两个交易日收盘
        drows = con.execute(
            "SELECT close FROM stock_daily WHERE code=? ORDER BY d DESC LIMIT 2",
            (code,)).fetchall()
        prev = drows[1][0] if len(drows) >= 2 else None
        bt = CONF["beta_tung"][code]
        shift = bt * rt                      # 钨价动量带来的同向平移
        lo = px * (1 + b1 * (prem - 1) + shift)
        hi = px * (1 + b2 * (prem - 1) + shift)
        res["stocks"].append({"code": code, "name": names[code], "price": px,
                              "prev": prev,
                              "lo": round(lo, 2), "hi": round(hi, 2),
                              "mid": round((lo + hi) / 2, 2)})
    con.close()
    return res

if __name__ == "__main__":
    r = compute()
    print(f"现货中值 {r['spot']} 万/标吨　政策：一级{r['n1']}条 二级{r['n2']}条　溢价 {r['premium']-1:+.1%}　钨价动量 {r['tung_ret']:+.1%}")
    print(f"有效钨价 {r['eff_price']} 万/标吨")
    for s in r["stocks"]:
        print(f"  {s['name']}({s['code']}) 现价 {s['price']:.2f} → 弹性区间 {s['lo']:.2f} ~ {s['hi']:.2f}（中值 {s['mid']:.2f}）")
