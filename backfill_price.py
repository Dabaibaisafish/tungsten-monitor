# -*- coding: utf-8 -*-
"""回补历史钨价：把中钨在线往期「钨市场行情」文章里的价格区间挖出来，填进 price 表。

为什么需要：每日只抓当天一条，图要看趋势得攒几十天。
往期正文里普遍有一句「55%钨精矿价格区间约在34-38万元/标吨……」，
配上「发布于 2026年12月17日」，就能还原历史。
"""
import re, sys, time, sqlite3, datetime as dt
import requests
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import fetch_price as fp

BASE = "https://news.chinatungsten.com"
LIST = BASE + "/cn/tungsten-product-news.html?start={}"
PAGES = 30          # 每页 5 篇，30 页≈150 篇，约覆盖 1.5~2 个月
SLEEP = 0.5         # 礼貌间隔，别给对方站点压力

def text_of(url):
    r = requests.get(url, headers=fp.HDR, timeout=20)
    r.encoding = "utf-8"
    t = re.sub(r"<script.*?</script>", " ", r.text, flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t))

def day_of(txt):
    m = re.search(r"发布于\s*(20\d{2})年(\d{1,2})月(\d{1,2})日", txt)
    return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else None

def collect():
    con = fp.init()
    have = {(d, i) for d, i in con.execute("SELECT d, item FROM price")}
    seen, days, saved = set(), set(), 0
    for pg in range(PAGES):
        try:
            r = requests.get(LIST.format(pg * 5), headers=fp.HDR, timeout=20)
            r.encoding = "utf-8"
        except Exception as e:
            print("  列表页失败", pg, type(e).__name__); break
        links = list(dict.fromkeys(re.findall(
            r'href="(/cn/tungsten-product-news/\d+-[a-z]+-\d+\.html)"', r.text)))
        if not links:
            break
        for link in links:
            if link in seen:
                continue
            seen.add(link)
            try:
                txt = text_of(BASE + link)
                time.sleep(SLEEP)
            except Exception:
                continue
            day = day_of(txt)
            if not day:
                continue
            data = fp.parse(txt)
            if "钨精矿55%" not in data:      # 钼/稀土行情文，跳过
                continue
            days.add(day)
            for k, (lo, hi, mid, unit) in data.items():
                if (day, k) in have:
                    continue
                con.execute("INSERT OR IGNORE INTO price VALUES(?,?,?,?,?,?)",
                            (day, k, lo, hi, mid, unit))
                have.add((day, k)); saved += 1
            con.commit()
        print(f"  第 {pg+1} 页：累计 {len(days)} 天 / {saved} 条")
    con.close()
    return days, saved

if __name__ == "__main__":
    days, saved = collect()
    if days:
        ds = sorted(days)
        print(f"补入 {saved} 条，覆盖 {len(days)} 个交易日：{ds[0]} ~ {ds[-1]}")
    else:
        print("未抓到历史行情，检查网络或页面结构")
