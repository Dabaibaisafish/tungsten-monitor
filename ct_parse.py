# -*- coding: utf-8 -*-
"""中钨在线页面解析（2026-12 改版后的结构）。

改版后文章链接形如 /cn/tungsten-product-news/175939-tpn-15530.html，
锚文本里混着栏目名、标题、发布时间、阅读数。按「链接命名规则」定位文章、
再逐层剥掉噪音，比依赖 CSS 类名更抗改版。
"""
import re
from urllib.parse import urljoin

ART = re.compile(r'/cn/[a-z\-]+/(\d{6})-[a-z]{3}-\d+\.html')
CAT = ("稀土知识新闻价格", "钨业新闻", "钼业新闻", "钨价格", "钼价格",
       "硬质合金/钨钢价格", "钨钢-钨金首饰价格", "钨钢镖杆-镖筒价格")
TIME = re.compile(r'\s*\d+\s*(分钟|小时|天|周|月)前.*$')
JUNK = re.compile(r'(浏览|点击数|^20\d{2}-\d{1,2}-\d{1,2})')
LEAD_NUM = re.compile(r'^\d+\s+')

def clean(inner):
    """从锚文本里剥出标题。"""
    t = re.sub(r'<[^>]+>', ' ', inner)
    t = t.replace('&nbsp;', ' ').replace('&amp;', '&')
    t = re.sub(r'\s+', ' ', t).strip()
    t = TIME.sub('', t)                      # 去掉「3 分钟前 12」
    changed = True
    while changed:                           # 去掉「钨业新闻 1 」这类栏目前缀
        changed = False
        for c in CAT:
            if t.startswith(c):
                t = t[len(c):].strip()
                changed = True
    t = LEAD_NUM.sub('', t)                  # 去掉列表序号
    t = re.sub(r'\s+\d+$', '', t).strip()    # 去掉末尾阅读数
    return t

def parse_articles(html, base="https://news.chinatungsten.com"):
    out, seen = [], set()
    for m in re.finditer(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', html, re.S | re.I):
        href, inner = m.group(1), m.group(2)
        if not ART.search(href):
            continue
        title = clean(inner)
        if len(title) < 8 or JUNK.search(title) or title in CAT:
            continue
        url = urljoin(base, href)
        if url in seen:
            continue
        seen.add(url)
        out.append((title, url))
    return out
