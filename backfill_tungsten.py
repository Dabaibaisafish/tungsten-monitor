# -*- coding: utf-8 -*-
"""回填历史钨价：从中钨在线往期「钨市行情」文章里抽取 65% 黑钨精矿 / 白钨精矿报价。

背景：
  每日抓取用的是「55%钨精矿价格区间」，但该表述只在最近两个月的稿件里出现；
  往期（2024-12 起可回溯）统一写作「65%黑钨精矿价格报 XX 万元/标吨」，
  这是国标一级黑钨精矿（65% WO3）的行业标准报价，粒度更权威。
  两种品种**分开存**，不混进同一条序列，避免定义漂移污染动量因子。

用法：
  python backfill_tungsten.py           # 回填到 2024-12-01
  python backfill_tungsten.py --dry     # 只统计不写库
"""
import re, sys, time, sqlite3, datetime as dt
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests, urllib3
urllib3.disable_warnings()

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import fetch_price as fp

BASE = "https://news.chinatungsten.com"
LIST = BASE + "/cn/tungsten-news/tungsten-product-news.html?start={}"
CUTOFF = "2024-12-01"     # 目标回溯起点
MAX_START = 1400          # 列表翻页上限（start=1400 约对应 2024 年年中）
STEP = 10                 # 实测每页 10 篇
WORKERS = 6

DATE = re.compile(r"发布于\s*(20\d{2})年(\d{1,2})月(\d{1,2})日")


def grab(txt, label):
    """在「65%X精矿」之后 30 字内取报价，兼容区间写法。"""
    pat = re.compile(r"65%\s*" + label + r"[\s\S]{0,30}?(\d+(?:\.\d+)?)"
                     r"(?:\s*[-–~至]\s*(\d+(?:\.\d+)?))?\s*万元/标吨")
    m = pat.search(txt)
    if not m:
        return None
    lo = float(m.group(1))
    hi = float(m.group(2) or m.group(1))
    if not (1 <= lo <= 500 and 1 <= hi <= 500):
        return None
    return min(lo, hi), max(lo, hi)


def parse_body(txt):
    """返回 (day, {item: (lo, hi)})。"""
    m = DATE.search(txt)
    if not m:
        return None, {}
    day = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    out = {}
    for item, label in (("黑钨精矿65%", "黑钨精矿"), ("白钨精矿65%", "白钨精矿")):
        g = grab(txt, label)
        if g:
            out[item] = g
    # 顺手收标准 55% 区间（近期稿件才有）
    std = fp.parse(txt)
    if "钨精矿55%" in std:
        lo, hi, _mid, _u = std["钨精矿55%"]
        out["钨精矿55%"] = (lo, hi)
    return day, out


def normalize(html):
    t = re.sub(r"<script.*?</script>", " ", html, flags=re.S)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", t)


def listing(start):
    u = LIST.format(start)
    for _ in range(3):
        try:
            r = requests.get(u, headers=fp.HDR, timeout=30, verify=False)
            r.encoding = r.apparent_encoding or "utf-8"
            html = r.text
            pairs = []
            for m in re.finditer(r'<a\b[^>]*href="(/cn/[a-z\-]+/\d+-[a-z]+-\d+\.html)"[^>]*>(.*?)</a>',
                                 html, re.S):
                title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m.group(2))).strip()
                pairs.append((title, BASE + m.group(1)))
            return pairs
        except Exception:
            time.sleep(1.2)
    return []


def fetch_one(url):
    for _ in range(2):
        try:
            r = requests.get(url, headers=fp.HDR, timeout=30, verify=False)
            r.encoding = "utf-8"
            return url, normalize(r.text)
        except Exception:
            time.sleep(0.8)
    return url, None


def main(dry=False):
    print("① 翻列表，收集含「钨」的文章链接…")
    cand, seen = [], set()
    for start in range(0, MAX_START + 1, STEP):
        pairs = listing(start)
        if not pairs:
            print(f"   start={start} 无结果，收尾")
            break
        for title, url in pairs:
            if url in seen:
                continue
            seen.add(url)
            if "钨" not in title:
                continue
            if "钼" in title and "钨" not in title.replace("钼", ""):
                continue
            cand.append((title, url))
        print(f"   start={start:5d} 候选累计 {len(cand)}")
        time.sleep(0.15)

    print(f"② 抓正文（{len(cand)} 篇，{WORKERS} 并发）…")
    rows = {}
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        for i, (url, txt) in enumerate(ex.map(fetch_one, [u for _t, u in cand]), 1):
            if txt:
                day, data = parse_body(txt)
                if day and data and day >= CUTOFF:
                    rows[day] = data          # 同日后到的覆盖前面（取最新一篇）
            if i % 50 == 0:
                print(f"   {i}/{len(cand)} 已命中 {len(rows)} 天")

    days = sorted(rows)
    print(f"③ 覆盖 {len(days)} 个日期：{days[0] if days else '-'} ~ {days[-1] if days else '-'}")
    for item in ("黑钨精矿65%", "白钨精矿65%", "钨精矿55%"):
        got = [d for d in days if item in rows[d]]
        print(f"   {item}: {len(got)} 天")

    if dry:
        for d in days[-5:]:
            print("  ", d, rows[d])
        return rows

    con = fp.init()
    n = 0
    for d in days:
        for item, (lo, hi) in rows[d].items():
            unit = "万元/标吨"
            mid = round((lo + hi) / 2, 2)
            cur = con.execute("SELECT 1 FROM price WHERE d=? AND item=?", (d, item)).fetchone()
            if cur:
                continue
            con.execute("INSERT INTO price VALUES(?,?,?,?,?,?)", (d, item, lo, hi, mid, unit))
            n += 1
    con.commit()
    print(f"④ 新增 {n} 条")
    con.close()
    return rows


if __name__ == "__main__":
    main(dry="--dry" in sys.argv)
