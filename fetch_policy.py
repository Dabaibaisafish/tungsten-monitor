# -*- coding: utf-8 -*-
"""政策/公告监控：自然资源部通知公告 + 行业媒体政策类标题。
只做“有没有出现钨相关管制/配额信号”的判断，不抓正文。"""
import re, sqlite3, datetime as dt, hashlib
import requests, urllib3
from bs4 import BeautifulSoup
from urllib.parse import urljoin
urllib3.disable_warnings()

DB = __import__("pathlib").Path(__file__).with_name("tungsten.db")
HDR = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}

# 一级：直接指向钨/稀有金属；二级：矿产资源总量、管制类相关
CORE = ["钨", "稀有金属", "开采总量", "出口管制", "两用物项", "战略矿产", "收储", "储备"]
REL  = ["矿产", "矿业权", "资源税", "配额", "指标", "规划", "整治", "安全生产"]

SOURCES = [("自然资源部", "https://www.mnr.gov.cn/gk/tzgg/"),
           ("中钨在线", "https://news.chinatungsten.com/")]

def init(db=DB):
    con = sqlite3.connect(db)
    con.execute("""CREATE TABLE IF NOT EXISTS policy(
        id TEXT PRIMARY KEY, d TEXT, source TEXT, title TEXT, url TEXT, level INTEGER)""")
    con.commit(); return con

def guess_date(text, url):
    m = re.search(r"t(20\d{6})", url) or re.search(r"/(20\d{2})(\d{2})/", url)
    if m:
        s = m.group(1)
        if len(s) == 8:
            return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    m = re.search(r"(20\d{2})年(\d{1,2})月(\d{1,2})日", text)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return dt.date.today().isoformat()

DOC = ["通知","公告","办法","规定","意见","规划","方案","批复","决定","标准","目录"]
POLICY_WORDS = ["管制","配额","指标","收储","管控","政策","关税","限制","禁止"]

def level_of(title, source):
    if source == "中钨在线":
        # 行业媒体只保留“政策类”标题，价格类行情不算政策信号
        if not any(k in title for k in POLICY_WORDS):
            return 0
        return 1 if "钨" in title else 2
    # 部委列表：必须是公文标题，排除导航栏目名
    if not any(k in title for k in DOC) or len(title) < 12:
        return 0
    if any(k in title for k in CORE): return 1
    if any(k in title for k in REL): return 2
    return 0

def fetch(url):
    r = requests.get(url, headers=HDR, timeout=20, verify=False)
    r.encoding = r.apparent_encoding or "utf-8"
    return r.text

def parse(html, url, source):
    out, seen = [], set()
    if source == "中钨在线":
        from ct_parse import parse_articles
        pairs = parse_articles(html, url.rsplit("/", 1)[0])
    else:
        s = BeautifulSoup(html, "lxml")
        pairs = [(a.get_text(" ", strip=True), urljoin(url, a.get("href") or ""))
                 for a in s.find_all("a")]
    for t, href in pairs:
        if len(t) < 10:
            continue
        lv = level_of(t, source)
        if lv == 0:
            continue
        u = href
        if not u or u in seen:
            continue
        seen.add(u)
        out.append((guess_date(t, u), source, t, u, lv))
    return out

def save(items, con=None):
    con = con or init(); n = 0
    for d, src, t, u, lv in items:
        i = hashlib.md5(u.encode()).hexdigest()[:16]
        cur = con.execute("SELECT 1 FROM policy WHERE id=?", (i,)).fetchone()
        con.execute("INSERT OR REPLACE INTO policy VALUES(?,?,?,?,?,?)", (i, d, src, t, u, lv))
        if not cur: n += 1
    con.commit(); return n

def collect(extra_urls=()):
    """返回 (条数, 新增一级政策列表)"""
    con = init(); total, fresh = 0, []
    for name, u in list(SOURCES) + [(x, x) for x in extra_urls]:
        try:
            items = parse(fetch(u), u, name)
            new = save(items, con=con)
            total += len(items)
            print(f"  {name}: {len(items)} 条，新增 {new}")
            if name != "中钨在线":
                fresh += [t for d, src, t, uu, lv in items if lv == 1]
        except Exception as e:
            print(f"  {name}: 跳过（{type(e).__name__}）")
    con.close()
    return total, fresh

def selftest():
    cases = [
        ("商务部 海关总署公告2025年第10号 对钨相关物项实施出口管制", "自然资源部", 1),
        ("自然资源部关于下达2026年度钨矿开采总量控制指标的通知", "自然资源部", 1),
        ("关于开展矿山安全生产督查的通知", "自然资源部", 2),
        ("自然资源部关于2026年第十二批规划编制单位甲级资质认定的公告", "自然资源部", 2),
        ("国家粮食和物资储备局", "自然资源部", 0),
        ("钨精矿与仲钨酸铵（APT）价格维稳", "中钨在线", 0),
        ("出口管制升级，钨海外供应趋紧", "中钨在线", 1),
    ]
    ok = 0
    for t, src, want in cases:
        got = level_of(t, src)
        flag = "OK " if got == want else "FAIL"
        ok += got == want
        print(f"{flag} 期望{want} 实得{got} | {t[:36]}")
    print(f"自检 {ok}/{len(cases)} 通过")

if __name__ == "__main__":
    if "--selftest" in __import__("sys").argv:
        selftest(); raise SystemExit
    n, fresh = collect()
    print("合计", n, "条；一级政策", len(fresh))
    con = init()
    for r in con.execute("SELECT d,source,title,level FROM policy ORDER BY d DESC LIMIT 10"):
        print(r)
