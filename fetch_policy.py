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

NOISE = ["招聘","遴选","考试","估价师","地图","测绘","资质认定","规划编制单位","城乡规划",
         "国土空间规划","不动产登记","海域","海岛","督察局","人事","培训","科普","展览",
         "评选","征文","演讲","座谈","挂牌","命名","表彰","调研","土地储备","博士后",
         "考察对象","专家库","递补","招收","征求意见情况","评审专家",
         # 2026-12-24 复发：标题含「矿业权」的行业通告被误判成二级政策
         "协会","评估师","征求意见","公示","名单","学术","期刊","资质"]
# 一级：真正改变钨供需或贸易规则的信号
L1 = ["开采总量","总量控制指标","两用物项","出口管制","收储","出口配额","战略矿产"]
# 二级：钨/稀有金属相关的矿业权与规划管理
L2 = ["钨","稀有金属","矿业权","矿产资源规划","开采指标"]


def level_of(title, source):
    """政策分级（2026-12 收紧）。

    旧口径只要标题里有「矿产/规划/整治」就算二级，导致回填时 2025 年以来
    157 条「国土空间规划资质认定」「国土整治中心招收博士后」之类行政公告
    全被当成二级政策。90 天窗口里堆二十几条，政策溢价直接顶到 12% 上限，
    因子彻底失真。现在先剔行政噪音，再要求真正指向钨/战略矿产/供给管制。
    """
    if source == "中钨在线":
        if not any(k in title for k in POLICY_WORDS):
            return 0
        return 1 if "钨" in title else 2
    if any(n in title for n in NOISE):
        return 0
    if any(k in title for k in L1):
        return 1
    if any(k in title for k in L2):
        return 2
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
        ("商务部 海关总署公告 对钨相关物项实施出口管制", "自然资源部", 1),
        ("自然资源部关于下达2025年度钨矿开采总量控制指标（第一批）的通知", "自然资源部", 1),
        ("自然资源部关于湖南省汝城县茶山脚钨矿等9个矿山地质环境保护与土地复垦方案通过审查的公告", "自然资源部", 2),
        ("自然资源部关于2026年第十二批规划编制单位甲级资质认定的公告", "自然资源部", 0),
        ("自然资源部国土整治中心关于递补考察对象的公告", "自然资源部", 0),
        ("自然资源部 财政部关于做好运用地方政府专项债券支持土地储备有关工作的通知", "自然资源部", 0),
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
