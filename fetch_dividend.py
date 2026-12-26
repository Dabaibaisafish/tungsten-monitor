# -*- coding: utf-8 -*-
"""分红数据：从新浪分红送配页抓「每 10 股派息」与除权除息日，落库。
银行股每年可能派两次（中期 + 年度），所以股息率必须按「近 12 个月已除权的派息合计」滚动计算。
"""
import re, sqlite3, requests
from pathlib import Path

DB = Path(__file__).with_name("tungsten.db")
H = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn"}
CODES = {"601398": "工商银行", "601288": "农业银行"}


def init(con):
    con.execute("""CREATE TABLE IF NOT EXISTS dividend(
        code TEXT, announce TEXT, per_share REAL, ex_date TEXT,
        PRIMARY KEY(code, ex_date))""")
    con.commit()


def fetch(code):
    u = (f"http://vip.stock.finance.sina.com.cn/corp/go.php/"
         f"vISSUE_ShareBonus/stockid/{code}.phtml")
    r = requests.get(u, headers=H, timeout=20)
    r.encoding = "gbk"
    m = re.search(r'id="sharebonus_1".*?</table>', r.text, re.S)
    if not m:
        return []
    out = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(0), re.S):
        cells = [re.sub(r"<[^>]+>", "", c).strip().replace("&nbsp;", "")
                 for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S)]
        # 行格式：公告日期 | 送股 | 转增 | 派息(每10股) | 进度 | 除权除息日 | 股权登记日 | ...
        if len(cells) < 6:
            continue
        ann, pay, ex = cells[0], cells[3], cells[5]
        if not re.match(r"\d{4}-\d{2}-\d{2}", ann) or not re.match(r"\d{4}-\d{2}-\d{2}", ex):
            continue
        try:
            per = float(pay) / 10.0        # 每 10 股 → 每股
        except ValueError:
            continue
        if per > 0:
            out.append((ann, per, ex))
    return out


def collect():
    con = sqlite3.connect(DB)
    init(con)
    n = 0
    for code, name in CODES.items():
        try:
            rows = fetch(code)
        except Exception as e:
            print(f"  {name} 分红失败: {type(e).__name__}")
            continue
        for ann, per, ex in rows:
            con.execute("INSERT OR REPLACE INTO dividend VALUES(?,?,?,?)",
                        (code, ann, per, ex))
            n += 1
        print(f"  {name} {code}: {len(rows)} 次派息，最近 {rows[0][2] if rows else '—'}")
    con.commit()
    con.close()
    return n


if __name__ == "__main__":
    print("分红", collect(), "条")
