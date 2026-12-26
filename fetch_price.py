# -*- coding: utf-8 -*-
"""抓取中钨在线每日钨市行情中的价格区间，落库 SQLite。"""
import re, sqlite3, datetime as dt
import requests
from pathlib import Path

URL = "https://news.chinatungsten.com/cn/tungsten-news/tungsten-product-news.html"
HDR = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                     "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"}
DB = Path(__file__).with_name("tungsten.db")

# 品种, 正则, 单位
PATTERNS = [
    ("钨精矿55%", r"55%\s*钨精矿价格[^0-9]{0,10}(\d+(?:\.\d+)?)\s*[-–~至]\s*(\d+(?:\.\d+)?)\s*万元/标吨", "万元/标吨"),
    ("APT",      r"仲钨酸铵[（(]?APT[)）]?价格[^0-9]{0,10}(\d+(?:\.\d+)?)\s*[-–~至]\s*(\d+(?:\.\d+)?)\s*万元/吨", "万元/吨"),
    ("钨粉",     r"钨粉价格[^0-9]{0,10}(\d+(?:\.\d+)?)\s*[-–~至]\s*(\d+(?:\.\d+)?)\s*万元/吨", "万元/吨"),
    ("碳化钨粉", r"碳化钨粉[^0-9]{0,12}(\d+(?:\.\d+)?)\s*[-–~至]\s*(\d+(?:\.\d+)?)\s*万元/吨", "万元/吨"),
    ("70钨铁",   r"70钨铁价格约?\s*(\d+(?:\.\d+)?)\s*[-–~至]\s*(\d+(?:\.\d+)?)\s*万元/吨", "万元/吨"),
]
LONG_ORDER = r"55%黑钨精矿\s*(\d+(?:\.\d+)?)\s*万元/标吨"

# 65% 国标一级钨精矿：往期稿件与部分日报用「65%黑钨精矿价格报 X 万元/标吨」，
# 单价或区间都出现过，所以区间部分设为可选。历史回填（backfill_tungsten.py）
# 用的就是这一口径，日常也一并抓，才能让序列持续向前延伸。
OPT_PATTERNS = [
    ("黑钨精矿65%", r"65%\s*黑钨精矿[\s\S]{0,30}?(\d+(?:\.\d+)?)(?:\s*[-–~至]\s*(\d+(?:\.\d+)?))?\s*万元/标吨"),
    ("白钨精矿65%", r"65%\s*白钨精矿[\s\S]{0,30}?(\d+(?:\.\d+)?)(?:\s*[-–~至]\s*(\d+(?:\.\d+)?))?\s*万元/标吨"),
]

def init(db=DB):
    con = sqlite3.connect(db)
    con.execute("""CREATE TABLE IF NOT EXISTS price(
        d TEXT, item TEXT, low REAL, high REAL, mid REAL, unit TEXT,
        PRIMARY KEY(d,item))""")
    con.commit(); return con

def fetch_text(url=URL, timeout=20):
    r = requests.get(url, headers=HDR, timeout=timeout)
    r.raise_for_status()
    r.encoding = r.apparent_encoding or "utf-8"
    return r.text

def parse(html):
    txt = re.sub(r"<[^>]+>", " ", html)
    txt = re.sub(r"\s+", " ", txt)
    out = {}
    for name, pat, unit in PATTERNS:
        m = re.search(pat, txt)
        if m:
            lo, hi = float(m.group(1)), float(m.group(2))
            out[name] = (lo, hi, round((lo + hi) / 2, 2), unit)
    for name, pat in OPT_PATTERNS:
        m = re.search(pat, txt)
        if m:
            lo = float(m.group(1))
            hi = float(m.group(2)) if m.group(2) else lo
            out[name] = (min(lo, hi), max(lo, hi), round((lo + hi) / 2, 2), "万元/标吨")
    m = re.search(LONG_ORDER, txt)
    if m:
        v = float(m.group(1))
        out["长单55%黑钨精矿"] = (v, v, v, "万元/标吨")
    return out

def save(data, day=None, con=None):
    day = day or dt.date.today().isoformat()
    con = con or init()
    for k, (lo, hi, mid, unit) in data.items():
        con.execute("INSERT OR REPLACE INTO price VALUES(?,?,?,?,?,?)",
                    (day, k, lo, hi, mid, unit))
    con.commit(); return len(data)

if __name__ == "__main__":
    import sys
    if "--long" in sys.argv:      # 手工录入长单价：python fetch_price.py --long 40.5
        v = float(sys.argv[sys.argv.index("--long") + 1])
        con = init(); save({"长单55%黑钨精矿": (v, v, v, "万元/标吨")}, con=con); con.close()
        print(f"长单55%黑钨精矿 已录入 {v} 万元/标吨（{dt.date.today()}）")
        raise SystemExit
    html = fetch_text()
    d = parse(html)
    con = init(); n = save(d, con=con); con.close()
    for k, v in d.items():
        print(f"{k:20s} {v[0]}-{v[1]} 中值 {v[2]} {v[3]}")
    print(f"已写入 {n} 条")
