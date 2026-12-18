# -*- coding: utf-8 -*-
"""抓取新闻标题 + 关键词打分（把“新闻强度评分卡”做成规则引擎）。"""
import re, sqlite3, datetime as dt, hashlib
import requests
from bs4 import BeautifulSoup
from pathlib import Path
from urllib.parse import urljoin

BASE = "https://news.chinatungsten.com"
PAGES = [""]   # 首页已含各类新闻，栏目页路径改版后不稳定
HDR = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}
DB = Path(__file__).with_name("tungsten.db")

# 关键词权重：正=利多价格，负=利空/降温
WEIGHTS = {
    "出口管制": 5, "两用物项": 4, "禁止出口": 4, "管制清单": 3,
    "开采总量": 4, "配额": 3, "指标": 2, "收储": 4, "战略储备": 4,
    "停产": 3, "督查": 2, "安全检查": 2, "环保": 1, "事故": 3,
    "长单": 2, "上调": 2, "提价": 2, "涨价": 1, "挺价": 1, "惜售": 1,
    "新高": 1, "暴涨": 1, "紧缺": 1, "缺口": 1,
    "下调": -2, "回落": -2, "松动": -2, "下跌": -2, "观望": -1, "僵持": -1,
    "替代": -1, "需求疲软": -3, "订单不足": -2,
}
def init(db=DB):
    con = sqlite3.connect(db)
    con.execute("""CREATE TABLE IF NOT EXISTS news(
        id TEXT PRIMARY KEY, d TEXT, title TEXT, url TEXT, score INTEGER, hits TEXT)""")
    con.commit(); return con

def score(title):
    hits, total = [], 0
    for k, w in WEIGHTS.items():
        if k in title:
            hits.append(k); total += w
    return total, ",".join(hits)

def fetch(page=BASE + PAGES[0]):
    r = requests.get(page, headers=HDR, timeout=20)
    r.encoding = r.apparent_encoding or "utf-8"
    return r.text

def parse(html, base=BASE):
    """2026-12 改版后走 ct_parse 的链接规则，不再依赖 contentheading。"""
    from ct_parse import parse_articles
    return parse_articles(html, base)

def save(items, con=None, day=None):
    con = con or init(); day = day or dt.date.today().isoformat(); n = 0
    if not items:            # 解析为空多为站点临时变动，保留旧数据，不清表
        return 0
    con.execute("DELETE FROM news WHERE d=?", (day,))   # 当天重抓时先清空，避免陈旧行残留
    for t, u in items:
        t = " ".join(t.split())                      # 兜底：压掉换行与多余空白
        if len(t) < 8 or "浏览" in t or t in ("稀土知识新闻价格", "钨业新闻"):
            continue                                 # 导航/阅读数一类噪音直接丢
        i = hashlib.md5(u.encode()).hexdigest()[:16]
        sc, hits = score(t)
        con.execute("INSERT OR REPLACE INTO news VALUES(?,?,?,?,?,?)", (i, day, t, u, sc, hits))
        n += 1
    con.commit(); return n

if __name__ == "__main__":
    con = init()
    total = 0
    for p in PAGES:
        try:
            total += save(parse(fetch(BASE + p)), con=con)
        except Exception as e:
            print("跳过", p, type(e).__name__)
    rows = con.execute("SELECT title,score,hits FROM news ORDER BY score DESC LIMIT 8").fetchall()
    for t, s, h in rows:
        print(f"[{s:+d}] {t[:60]}  ({h})")
    print("共入库", total, "条")
