# -*- coding: utf-8 -*-
"""回填历史政策：自然资源部通知公告（分页） + 中钨在线政策类标题。

为什么需要：
  原来每次只抓列表首页，库里只有 2026-11-26 起的 4 条，政策日样本 11 个，
  根本没法判断「政策溢价」这个因子到底有没有用。回填后政策日样本可扩大数倍。

覆盖能力（实测）：
  自然资源部 通知公告 最多约 45 页，可回溯到 2024 年年中；
  中钨在线 列表翻到 start=1400 约到 2024 年年中。
  更早的 2022~2023 年该站无可用分页入口，暂不覆盖。
  商务部/海关总署站点在本环境不可达（404 / ConnectionError），出口管制类公告
  只能靠行业媒体转述，或后续手工补录。

用法：python backfill_policy.py [--dry]
"""
import re, sys, time, hashlib, sqlite3
from pathlib import Path

import requests, urllib3
from bs4 import BeautifulSoup
from urllib.parse import urljoin
urllib3.disable_warnings()

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import fetch_policy as fpol

HDR = fpol.HDR
MNR = "https://www.mnr.gov.cn/gk/tzgg/index_{}.html"
MNR0 = "https://www.mnr.gov.cn/gk/tzgg/"
CT_BASE = "https://news.chinatungsten.com"
CT_LIST = CT_BASE + "/cn/tungsten-news/tungsten-product-news.html?start={}"
CUTOFF = "2024-01-01"
MAX_PAGES = 46
CT_MAX_START = 1400


def get(url):
    for _ in range(3):
        try:
            r = requests.get(url, headers=HDR, timeout=30, verify=False)
            r.encoding = r.apparent_encoding or "utf-8"
            return r.text
        except Exception:
            time.sleep(1.0)
    return None


def mnr_items(pg):
    url = MNR0 if pg == 0 else MNR.format(pg)
    html = get(url)
    if not html:
        return None
    s = BeautifulSoup(html, "lxml")
    out = []
    for a in s.find_all("a"):
        t = a.get_text(" ", strip=True)
        h = a.get("href") or ""
        if len(t) < 10:
            continue
        u = urljoin(url, h)
        d = fpol.guess_date(t, u)
        lv = fpol.level_of(t, "自然资源部")
        if lv:
            out.append((d, "自然资源部", t, u, lv))
    return out


def ct_policy_candidates():
    """中钨在线列表里带政策词的标题（先只看标题，省钱）。"""
    cand, seen = [], set()
    for start in range(0, CT_MAX_START + 1, 10):
        html = get(CT_LIST.format(start))
        if not html:
            break
        for m in re.finditer(r'<a\b[^>]*href="(/cn/[a-z\-]+/\d+-[a-z]+-\d+\.html)"[^>]*>(.*?)</a>',
                             html, re.S):
            title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m.group(2))).strip()
            u = CT_BASE + m.group(1)
            if u in seen or len(title) < 8:
                continue
            seen.add(u)
            if "钨" not in title:
                continue
            if not any(k in title for k in fpol.POLICY_WORDS):
                continue
            cand.append((title, u))
        time.sleep(0.15)
    return cand


def ct_date(url):
    html = get(url)
    if not html:
        return None
    t = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.sub(r"<script.*?</script>", " ", html, flags=re.S)))
    m = re.search(r"发布于\s*(20\d{2})年(\d{1,2})月(\d{1,2})日", t)
    return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else None


def main(dry=False):
    items = []
    print("① 自然资源部 通知公告 分页…")
    for pg in range(0, MAX_PAGES):
        got = mnr_items(pg)
        if got is None:
            print(f"   index_{pg} 404，停止")
            break
        if got:
            ds = [d for d, *_ in got]
            print(f"   index_{pg}: 命中 {len(got)} 条，日期 {min(ds)} ~ {max(ds)}")
            items += got
            if max(ds) < CUTOFF:
                print("   已回溯到目标起点，停止")
                break
        else:
            print(f"   index_{pg}: 无政策类条目")
        time.sleep(0.2)

    print("② 中钨在线 政策类标题…")
    cands = ct_policy_candidates()
    print(f"   候选 {len(cands)} 条，逐条取日期")
    for i, (title, u) in enumerate(cands, 1):
        d = ct_date(u)
        if not d:
            continue
        lv = fpol.level_of(title, "中钨在线")
        if lv:
            items.append((d, "中钨在线", title, u, lv))
        if i % 20 == 0:
            print(f"   {i}/{len(cands)}")

    print(f"③ 合计 {len(items)} 条政策")
    for d, src, t, u, lv in sorted(items):
        print(f"   {d} L{lv} [{src}] {t[:40]}")

    if dry:
        return items

    con = fpol.init()
    n = 0
    for d, src, t, u, lv in items:
        i = hashlib.md5(u.encode()).hexdigest()[:16]
        cur = con.execute("SELECT 1 FROM policy WHERE id=?", (i,)).fetchone()
        if cur:
            continue
        con.execute("INSERT OR REPLACE INTO policy VALUES(?,?,?,?,?,?)", (i, d, src, t, u, lv))
        n += 1
    con.commit()
    con.close()
    print(f"④ 新增 {n} 条")
    return items


if __name__ == "__main__":
    main(dry="--dry" in sys.argv)
