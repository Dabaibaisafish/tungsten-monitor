# -*- coding: utf-8 -*-
"""生成单文件静态看板 index.html（无需联网、无外部 JS 依赖）。"""
import sqlite3, datetime as dt, html, json
import model as mdl
from model import CONF
from pathlib import Path

DB = Path(__file__).with_name("tungsten.db")
OUT = Path(__file__).with_name("index.html")

def load():
    con = sqlite3.connect(DB)
    price = con.execute("SELECT item,low,high,mid,unit,d FROM price ORDER BY d").fetchall()
    news = con.execute("SELECT title,url,score,hits,d FROM news ORDER BY score DESC, d DESC LIMIT 20").fetchall()
    hist = con.execute("""SELECT d, mid FROM price WHERE item='钨精矿55%' ORDER BY d""").fetchall()
    try:
        pol = con.execute("""SELECT d,source,title,url,level FROM policy
                             ORDER BY level ASC, d DESC LIMIT 6""").fetchall()
        last1 = con.execute("SELECT MAX(d) FROM policy WHERE level=1").fetchone()[0]
    except sqlite3.OperationalError:
        pol, last1 = [], None
    try:
        sd = {}
        for code, d, c in con.execute("""SELECT code,d,close FROM stock_daily
                                         ORDER BY code, d DESC"""):
            sd.setdefault(code, []).append((d, c))
        sd = {k: list(reversed(v))[-25:] for k, v in sd.items()}   # 取最近 25 个交易日
    except sqlite3.OperationalError:
        sd = {}
    con.close()
    return price, news, hist, pol, last1, sd

def spark(hist, w=640, h=180):
    """钨价中值走势：横轴按真实日期摆放（历史有断档也不会被拉成等距）。"""
    if len(hist) < 2:
        return ('<p class="hint">历史序列积累中：连续运行 2 天以上即可出图，'
                '或运行 python backfill_price.py 回补往期行情。</p>')
    data = [(dt.date.fromisoformat(d), v) for d, v in hist]
    d0, d1 = data[0][0], data[-1][0]
    span = (d1 - d0).days or 1
    vals = [v for _, v in data]
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.15 or 0.5
    ylo, yhi = lo - pad, hi + pad
    x0, x1, y0, y1 = 46, w - 30, 14, h - 30
    def px(d): return x0 + (d - d0).days / span * (x1 - x0)
    def py(v): return y1 - (v - ylo) / (yhi - ylo) * (y1 - y0)
    pts = [(px(d), py(v)) for d, v in data]
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    dots = "".join(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="#2F5597"/>' for x, y in pts)
    grid = ""
    for v in (hi, (hi + lo) / 2, lo):
        grid += (f'<line x1="{x0}" y1="{py(v):.1f}" x2="{x1}" y2="{py(v):.1f}" stroke="#f0f2f4"/>'
                 f'<text x="6" y="{py(v)+4:.1f}" font-size="10" fill="#9aa0a6">{v:g}</text>')
    ticks = sorted({data[0][0], data[len(data)//2][0], data[-1][0]})
    xlab = "".join(f'<text x="{px(d):.1f}" y="{h-8}" font-size="10" fill="#9aa0a6" '
                   f'text-anchor="middle">{d.strftime("%m-%d")}</text>' for d in ticks)
    lx, ly = pts[-1]
    last = data[-1][1]
    svg = (f'<svg viewBox="0 0 {w} {h}" width="100%" height="{h}" style="display:block">'
           f'{grid}<polyline points="{line}" fill="none" stroke="#2F5597" stroke-width="2.5"/>'
           f'{dots}<text x="{min(lx, x1-2):.1f}" y="{ly-10:.1f}" font-size="11" font-weight="700" '
           f'fill="#2F5597" text-anchor="end">{last:g}</text>{xlab}</svg>')
    return (svg + f'<p class="hint" style="margin:6px 0 0">共 {len(data)} 个观测日　'
                  f'{d0} ~ {d1}　区间 {lo:g} ~ {hi:g} 万元/标吨（点位为中值，非连续交易日）</p>')

STOCK_META = {"002378": "章源钨业", "000657": "中钨高新"}

def calc_data():
    """给看板互动测算准备数据：每个交易日 收盘价 + 当日双因子区间。"""
    import backtest
    con = sqlite3.connect(DB)
    spot = backtest.spot_series(con)
    out = {}
    for code in STOCK_META:
        b1, b2 = CONF["beta"][code]
        bt = CONF["beta_tung"][code]
        rows = con.execute(
            "SELECT d, close FROM stock_daily WHERE code=? ORDER BY d", (code,)).fetchall()
        ser = []
        for d, c in rows:
            p, _n1, _n2 = backtest.premium_on(con, d)
            rt = backtest.momentum_on(spot, d)
            c = float(c)
            lo = c * (1 + b1 * p + bt * rt)
            hi = c * (1 + b2 * p + bt * rt)
            ser.append({"d": d, "c": round(c, 2), "lo": round(lo, 2),
                        "hi": round(hi, 2), "mid": round((lo + hi) / 2, 2),
                        "p": round(p, 4)})
        out[code] = ser
    con.close()
    return out

def calc_block(data):
    """互动收益测算：选股票 + 买入/卖出日期，前端直接算（纯静态，无需后端）。"""
    js = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    opts = "".join('<option value="%s">%s %s</option>' % (c, STOCK_META[c], c)
                   for c in data if data[c])
    return """
<div class="calcbar">
  <select id="ccode">__OPTS__</select>
  <label>买入 <input type="date" id="cbuy"></label>
  <label>卖出 <input type="date" id="csell"></label>
  <button id="crun" type="button">测算</button>
</div>
<div id="cout" class="cres hint">选好买入、卖出日期后点「测算」。按日线收盘价计算：买入日非交易日取其后首个交易日，卖出日非交易日取其前最近交易日。</div>
<script>
var CALC = __JSON__;
function after(list, d){ for (var i=0;i<list.length;i++){ if(list[i].d>=d) return list[i]; } return null; }
function before(list, d){ var r=null; for (var i=0;i<list.length;i++){ if(list[i].d<=d) r=list[i]; else break; } return r; }
function pct(v){ return (v*100>=0?"+":"") + (v*100).toFixed(2) + "%"; }
var selCode = document.getElementById("ccode"),
    inBuy = document.getElementById("cbuy"),
    inSell = document.getElementById("csell");
function syncRange(){
  var a = CALC[selCode.value] || [];
  if (!a.length) return;
  var d0 = a[0].d, d1 = a[a.length-1].d;
  [inBuy, inSell].forEach(function(el){ el.min = d0; el.max = d1; });
}
selCode.onchange = syncRange;
syncRange();
document.getElementById("crun").onclick = function(){
  var code = selCode.value;
  var bd = inBuy.value, sd = inSell.value;
  var box = document.getElementById("cout");
  if (!bd || !sd) { box.innerHTML = "请先选择买入日和卖出日"; return; }
  var a = CALC[code] || [];
  if (!a.length) { box.innerHTML = "该股票暂无日线数据"; return; }
  var b = after(a, bd), s = before(a, sd);
  if (!b || !s || s.d < b.d) { box.innerHTML = "日期超出数据范围，或卖出日早于买入日"; return; }
  var first = a[0].d, last = a[a.length-1].d;
  var i0 = a.indexOf(b), i1 = a.indexOf(s), seg = [];
  for (var i=i0;i<=i1;i++) seg.push(a[i].c);
  var peak = seg[0], mdd = 0;
  for (var j=0;j<seg.length;j++){ if(seg[j]>peak) peak=seg[j]; if(seg[j]/peak-1<mdd) mdd=seg[j]/peak-1; }
  var ret = s.c/b.c - 1;
  var days = Math.round((new Date(s.d) - new Date(b.d))/86400000);
  var color = ret >= 0 ? "#C00000" : "#2E7D32";
  var hiSeg = Math.max.apply(null, seg), loSeg = Math.min.apply(null, seg);
  var rows = [];
  if (bd < first) rows.push("买入日 " + bd + " 早于数据起点 " + first + "，按最早可得交易日 " + b.d + " 计算");
  else if (b.d !== bd) rows.push("买入日 " + bd + " 非交易日，取其后首个交易日 " + b.d);
  if (sd > last) rows.push("卖出日 " + sd + " 晚于最新数据 " + last + "，按最新收盘 " + s.d + " 计算");
  else if (s.d !== sd) rows.push("卖出日 " + sd + " 非交易日，取其前最近交易日 " + s.d);
  rows.push("<b>买入</b> " + b.d + " 收盘 " + b.c.toFixed(2));
  rows.push("<b>卖出</b> " + s.d + " 收盘 " + s.c.toFixed(2));
  var tail = days >= 30 ? "，年化 " + pct(Math.pow(1+ret, 365/days)-1) : "";
  rows.push('<span style="color:' + color + ';font-weight:700;font-size:16px">' +
            (ret>=0?"收益率 ":"损失率 ") + pct(ret) + "</span>　持有 " +
            (i1-i0) + " 个交易日 / " + days + " 自然日" + tail);
  rows.push("期间最高 " + hiSeg.toFixed(2) + "　最低 " + loSeg.toFixed(2) +
            "　最大回撤 " + (mdd*100).toFixed(2) + "%");
  var band = b.lo.toFixed(2) + "–" + b.hi.toFixed(2);
  if (b.p <= 0.0000001) band += "（当日无政策溢价，收缩为单点）";
  rows.push("买入日模型区间 " + band + "　中值 " + b.mid.toFixed(2));
  rows.push("卖出价" + (s.c >= b.lo && s.c <= b.hi ? "落在" : "未落在") +
            "买入日模型区间内，相对中值 " + pct(s.c/b.mid - 1));
  box.innerHTML = rows.join("<br>");
  box.className = "cres";
};
</script>
""".replace("__OPTS__", opts).replace("__JSON__", js)

def stock_chart(rows, code, w=520, h=180):
    """近一月收盘价折线，末点标注最新价。rows=[(日期, 收盘)] 升序。"""
    name = STOCK_META.get(code, code)
    if len(rows) < 2:
        return (f'<div class="scard"><div class="st">{name} <span>{code}</span></div>'
                f'<p class="hint">数据不足，先运行 python fetch_stock.py</p></div>')
    vs = [v for _, v in rows]
    lo, hi = min(vs), max(vs)
    pad = (hi - lo) * 0.18 or 1
    ylo, yhi = lo - pad, hi + pad
    x0, x1, y0, y1 = 44, w - 52, 16, h - 28
    n = len(rows)
    def px(i): return x0 + i * (x1 - x0) / (n - 1)
    def py(v): return y1 - (v - ylo) / (yhi - ylo) * (y1 - y0)
    pts = " ".join(f"{px(i):.1f},{py(v):.2f}" for i, (_, v) in enumerate(rows))
    area = f"{px(0):.1f},{y1} " + pts + f" {px(n-1):.1f},{y1}"
    last, first = vs[-1], vs[0]
    chg = last / first - 1
    color = "#C00000" if chg >= 0 else "#2E7D32"
    d0, d1 = rows[0][0], rows[-1][0]
    ticks = sorted({0, n // 2, n - 1})
    xlab = "".join(f'<text x="{px(i):.1f}" y="{h-8}" font-size="10" fill="#9aa0a6" '
                   f'text-anchor="middle">{rows[i][0][5:]}</text>' for i in ticks)
    mid = (lo + hi) / 2
    grid = (f'<line x1="{x0}" y1="{py(mid):.1f}" x2="{x1}" y2="{py(mid):.1f}" '
            f'stroke="#eef0f2"/>'
            f'<text x="6" y="{py(hi)+11:.1f}" font-size="10" fill="#9aa0a6">{hi:.2f}</text>'
            f'<text x="6" y="{py(lo)+3:.1f}" font-size="10" fill="#9aa0a6">{lo:.2f}</text>')
    svg = (f'<svg viewBox="0 0 {w} {h}" width="100%" height="{h}" style="display:block">'
           f'{grid}'
           f'<polygon points="{area}" fill="{color}" opacity=".07"/>'
           f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2"/>'
           f'<circle cx="{px(n-1):.1f}" cy="{py(last):.2f}" r="4" fill="{color}"/>'
           f'<text x="{px(n-1)-6:.1f}" y="{py(last)-9:.1f}" font-size="11" '
           f'font-weight="700" fill="{color}" text-anchor="end">{last:.2f}</text>'
           f'{xlab}</svg>')
    arrow = "▲" if chg >= 0 else "▼"
    return (f'<div class="scard"><div class="st">{name} <span>{code}</span></div>'
            f'<div class="sv">{last:.2f} <em style="color:{color}">{arrow} {chg:+.2%}</em>'
            f'<small>近 {n} 个交易日</small></div>{svg}'
            f'<div class="su">{d0} → {d1}　区间 {lo:.2f} ~ {hi:.2f}</div></div>')

def signal(gap, spot):
    if spot == 0: return "—", ""
    r = gap / spot
    if r >= 0.08: return "报价强于成交，趋势待确认", "#C00000"
    if r >= 0.03: return "小幅升水，僵持偏强", "#BF8F00"
    if r > 0:     return "基本贴合", "#2E7D32"
    return "现货强于长单，趋势确认", "#1B5E20"

def build():
    price, news, hist, pol, last1, sd = load()
    day = hist[-1][0] if hist else dt.date.today().isoformat()
    p = {i[0]: i for i in price if i[5] == day}
    spot_mid = p["钨精矿55%"][3] if "钨精矿55%" in p else 0
    lon = None
    try:
        con = sqlite3.connect(DB)
        lon = con.execute("""SELECT d, mid FROM price WHERE item='长单55%黑钨精矿'
                             ORDER BY d DESC LIMIT 1""").fetchone()
        con.close()
    except sqlite3.Error:
        pass
    long_mid, long_day = None, None
    if "长单55%黑钨精矿" in p:
        long_mid, long_day = p["长单55%黑钨精矿"][3], day
    elif lon:
        long_mid, long_day = lon[1], lon[0]      # 当天没抓到，沿用最近一次报价
    gap = (long_mid - spot_mid) if (long_mid is not None and spot_mid) else None
    stale = (dt.date.fromisoformat(day) - dt.date.fromisoformat(long_day)).days if long_day else 0
    sig, color = signal(gap, spot_mid) if gap is not None else ("—", "#666")

    cards = ""
    for key, cn in [("钨精矿55%", "55% 钨精矿"), ("APT", "APT"), ("钨粉", "钨粉"),
                    ("碳化钨粉", "碳化钨粉"), ("70钨铁", "70 钨铁")]:
        if key in p:
            _i, lo, hi, mid, unit, _d = p[key]
            cards += (f'<div class="card"><div class="k">{cn}</div>'
                      f'<div class="v">{lo:g}–{hi:g}</div>'
                      f'<div class="u">{unit}　中值 {mid:g}</div></div>')

    gap_card = ""
    if gap is not None:
        gap_card = (f'<div class="card hl"><div class="k">长单 − 现货价差</div>'
                    f'<div class="v">{gap:+.2f}</div>'
                    f'<div class="u">万元/标吨　价差率 {gap/spot_mid:.1%}'
                    + (f'　长单取 {long_day}（{stale} 天前）' if stale > 0 else '')
                    + f'</div><div class="sig" style="color:{color}">{sig}</div></div>')

    stock_cards, stock_charts = "", ""
    for code in ("002378", "000657"):
        ser = sd.get(code) or []
        if not ser:
            continue
        last = ser[-1][1]
        prev = ser[-2][1] if len(ser) > 1 else last
        day_chg = last / prev - 1 if prev else 0
        c = "#C00000" if day_chg >= 0 else "#2E7D32"
        stock_cards += (f'<div class="card"><div class="k">{STOCK_META[code]} 今日</div>'
                        f'<div class="v">{last:.2f}</div>'
                        f'<div class="u">昨收 {prev:.2f}　'
                        f'<span style="color:{c}">{"▲" if day_chg>=0 else "▼"} {day_chg:+.2%}</span></div></div>')
        stock_charts += stock_chart(ser, code)
    stock_html = (f'<div class="sgrid">{stock_charts}</div>' if stock_charts
                  else '<p class="hint">尚无股价数据，运行 python fetch_stock.py 后刷新</p>')

    rows = ""
    for t, u, s, hits, d in news:
        cls = "pos" if s > 0 else ("neg" if s < 0 else "")
        rows += (f'<tr><td><a href="{html.escape(u)}" target="_blank">{html.escape(t)}</a></td>'
                 f'<td class="{cls}">{s:+d}</td><td class="hits">{html.escape(hits or "—")}</td>'
                 f'<td>{d}</td></tr>')

    # 政策 + 钨价动量 双因子弹性区间
    m = mdl.compute()
    target = ""
    for st in m["stocks"]:
        target += (f'<div class="card"><div class="k">{st["name"]} {st["code"]}</div>'
                   f'<div class="v">{st["lo"]:.2f}–{st["hi"]:.2f}</div>'
                   f'<div class="u">现价 {st["price"]:.2f}　中值 {st["mid"]:.2f}　'
                   f'偏离 {st["mid"]/st["price"]-1:+.1%}</div></div>')
    if target:
        target = (f'<div class="grid">{target}</div>'
                  f'<p class="hint" style="margin:10px 0 0">现货中值 {m["spot"]:g} 万/标吨　'
                  f'政策溢价 {m["premium"]-1:+.1%}（一级 {m["n1"]} 条 / 二级 {m["n2"]} 条）　'
                  f'钨价动量 {m["tung_ret"]:+.1%}（近 {CONF["tung_window"]} 日）　'
                  f'→ 有效钨价 {m["eff_price"]:g} 万/标吨。区间 = 政策弹性 + 钨价动量弹性。<br>'
                  f'参考有效期：{CONF["horizon"]} 个交易日（区间每日重算）。</p>')
    else:
        target = '<p class="hint">行情或价格数据缺失，未能计算。</p>'

    # 回测准确率（双因子口径，10 交易日政策日子样本）
    bt_section = ""
    try:
        import backtest
        con = sqlite3.connect(DB)
        bt_res = {code: backtest.evaluate(con, code) for code in CONF["beta"]}
        con.close()
        BT_H = CONF["horizon"]
        bt_cards = ""
        for code, name in STOCK_META.items():
            r = (bt_res.get(code) or {}).get(BT_H)
            if not r or not r["n_active"]:
                bt_cards += (f'<div class="card"><div class="k">{name} {code}</div>'
                             f'<div class="u">政策日样本不足</div></div>')
                continue
            a = r["agg"]
            bt_cards += (
                f'<div class="card"><div class="k">{name} {code}</div>'
                f'<div class="u">命中 {a["inside"]}/{a["n"]}　方向 {a["dir_ok"]}/{a["n"]}　'
                f'价格准确 {a["acc_tol"]}/{a["n"]}（±3%）　偏差 {a["mae"]:.1%}</div></div>')
        bt_section = (
            f'<div class="grid">{bt_cards}</div>'
            f'<p class="hint" style="margin:10px 0 0">回测 {BT_H} 交易日政策日子样本；'
            f'「价格准确」= 模型中值与远期收盘偏差 ≤3%；样本偏少，仅供参考。</p>')
    except Exception as e:
        bt_section = f'<p class="hint">回测暂不可用：{html.escape(str(e))}</p>'

    # 互动收益测算
    try:
        calc_html = calc_block(calc_data())
    except Exception as e:
        calc_html = f'<p class="hint">收益测算暂不可用：{html.escape(str(e))}</p>'

    # 政策信号
    pr = ""
    for d, src, t, u, lv in pol:
        tag = '<span class="tag1">钨直接相关</span>' if lv == 1 else '<span class="tag2">矿产/管制相关</span>'
        pr += (f'<tr><td>{d}</td><td>{html.escape(src)}</td>'
               f'<td><a href="{html.escape(u)}" target="_blank">{html.escape(t)}</a></td><td>{tag}</td></tr>')
    if last1:
        days = (dt.date.fromisoformat(day) - dt.date.fromisoformat(last1)).days
        pol_note = f'距最近一次「钨直接相关」政策：<b>{days}</b> 天（{last1}）。政策类信号通常领先价格 1–2 个月。'
    else:
        pol_note = '当前库内没有「钨直接相关」政策记录，说明近期无新的管制/配额类文件。'

    page = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>钨价监测看板 {day}</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;
background:#f5f6f8;color:#1a1a1a}}
header{{background:#1F3864;color:#fff;padding:18px 22px}}
header h1{{margin:0;font-size:19px;font-weight:600}}
header p{{margin:6px 0 0;font-size:12px;opacity:.8}}
.wrap{{max-width:1080px;margin:0 auto;padding:18px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:12px}}
.card{{background:#fff;border-radius:10px;padding:14px 16px;box-shadow:0 1px 3px rgba(0,0,0,.07)}}
.card.hl{{border:1px solid #C6E0B4;background:#f6fbf3}}
.k{{font-size:12px;color:#777}}.v{{font-size:20px;font-weight:700;margin:6px 0 2px}}
.u{{font-size:11px;color:#999}}.sig{{font-size:12px;margin-top:6px;font-weight:600}}
section{{background:#fff;border-radius:10px;padding:16px 18px;margin-top:16px;box-shadow:0 1px 3px rgba(0,0,0,.07)}}
section h2{{font-size:14px;margin:0 0 12px;color:#1F3864}}
table{{width:100%;border-collapse:collapse;font-size:13px}}
th,td{{padding:8px 6px;border-bottom:1px solid #eee;text-align:left;vertical-align:top}}
th{{color:#888;font-weight:500;font-size:12px}}
td.n,th.n{{text-align:right}}
a{{color:#2F5597;text-decoration:none}}a:hover{{text-decoration:underline}}
.pos{{color:#C00000;font-weight:600}}.neg{{color:#2E7D32;font-weight:600}}
.hits{{color:#999;font-size:11px}}
.hint{{color:#999;font-size:12px}}
.tag1{{background:#FCE4D6;color:#C00000;padding:2px 6px;border-radius:4px;font-size:11px}}
.tag2{{background:#EEE;color:#666;padding:2px 6px;border-radius:4px;font-size:11px}}
.sgrid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:14px}}
.scard{{border:1px solid #eef0f2;border-radius:8px;padding:10px 12px}}
.st{{font-size:12px;color:#777}}.st span{{color:#b0b6bd;margin-left:4px}}
.sv{{font-size:18px;font-weight:700;margin:4px 0 2px}}
.sv em{{font-style:normal;font-size:12px;font-weight:600;margin-left:6px}}
.sv small{{font-weight:400;color:#9aa0a6;font-size:11px;margin-left:6px}}
.su{{font-size:11px;color:#9aa0a6;margin-top:4px}}
footer{{text-align:center;color:#aaa;font-size:11px;padding:18px}}
.calcbar{{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-bottom:12px}}
.calcbar select,.calcbar input{{font-size:13px;padding:6px 8px;border:1px solid #dfe3e8;
border-radius:6px;background:#fff;color:#1a1a1a}}
.calcbar label{{font-size:12px;color:#777}}
.calcbar button{{font-size:13px;padding:7px 16px;border:0;border-radius:6px;
background:#1F3864;color:#fff;cursor:pointer}}
.calcbar button:hover{{background:#2F5597}}
.cres{{background:#fafbfc;border:1px solid #eef0f2;border-radius:8px;padding:12px 14px;
font-size:13px;line-height:1.9}}
</style></head><body>
<header><h1>钨价监测看板</h1><p>数据日期 {day}　·　源：中钨在线　·　仅供个人研究参考</p></header>
<div class="wrap">
<div class="grid">{cards}{gap_card}{stock_cards}</div>
<section><h2>55% 钨精矿 现货中值走势（万元/标吨）</h2>{spark(hist)}</section>
<section><h2>股价走势（近 1 月收盘价）</h2>{stock_html}</section>
<section><h2>政策 + 钨价动量 弹性区间</h2>{target}</section>
<section><h2>回测准确率（双因子口径）</h2>{bt_section}</section>
<section><h2>收益测算（选日期直接算）</h2>{calc_html}</section>
<section><h2>政策信号（部委公告 + 行业政策标题）</h2>
<p class="hint" style="margin:-4px 0 10px">{pol_note}</p>
<table><thead><tr><th>日期</th><th>来源</th><th>标题</th><th>级别</th></tr></thead>
<tbody>{pr or '<tr><td colspan=4 class=hint>暂无政策记录</td></tr>'}</tbody></table></section>
<section><h2>新闻信号（加权打分，正=利多，负=利空）</h2>
<table><thead><tr><th>标题</th><th class="n">分值</th><th>命中词</th><th>日期</th></tr></thead>
<tbody>{rows or '<tr><td colspan=4 class=hint>暂无数据</td></tr>'}</tbody></table></section>
</div><footer>由本地脚本生成 · 不构成投资建议</footer></body></html>"""
    OUT.write_text(page, encoding="utf-8")
    return OUT

if __name__ == "__main__":
    print("已生成", build())
