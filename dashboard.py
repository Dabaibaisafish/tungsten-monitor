# -*- coding: utf-8 -*-
"""生成单文件静态看板 index.html（无需联网、无外部 JS 依赖）。"""
import sqlite3, datetime as dt, html, json, math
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
# 银行股：与钨价/钨政策无因果关系，因此不进入上面任何双因子计算，
# 单独一节只给「行情 + 波动率区间」，避免把钨价动量硬套到银行上。
BANKS = {"601398": "工商银行", "601288": "农业银行"}
BANK_K = 1.15          # 与股票区间同一标定，只借用宽度系数，不借用因子


def _robust_sigma(closes, win=20):
    """稳健波动率：1.4826 × 20 日 |日收益| 的中位数。

    银行为高股息品种，每年除息会有一次 4%~6% 的断层（新浪日线未复权）。
    用普通标准差会被这一天抬高近一半，20 个交易日的区间跟着虚宽；
    中位数对单个离群点不敏感，能避开除息造成的假波动。
    """
    n = len(closes)
    if n < win + 1:
        return None
    rs = [abs(closes[i] / closes[i - 1] - 1) for i in range(n - win, n)]
    rs.sort()
    return 1.4826 * rs[len(rs) // 2]


def _bank_stats(con, code, bench_close):
    """算银行股的估值位置与分档统计（H=20 远期上涨占比）。"""
    rows = con.execute(
        "SELECT d, close FROM stock_daily WHERE code=? ORDER BY d", (code,)).fetchall()
    if len(rows) < 300:
        return None
    dates = [d for d, _ in rows]
    closes = [float(c) for _, c in rows]
    try:
        div = con.execute(
            "SELECT ex_date, per_share FROM dividend WHERE code=? ORDER BY ex_date",
            (code,)).fetchall()
    except sqlite3.OperationalError:
        div = []
    dy = []
    for d, c in zip(dates, closes):
        day = dt.date.fromisoformat(d)
        recent = [v for ex, v in div
                  if 0 <= (day - dt.date.fromisoformat(ex)).days <= 365]
        # 银行 2025 年起改半年派，跨期会让近一年里落进 3 期、把股息率抬高近一半；
        # 一年最多算两期（最近两期），改制前后都不会出现重复计息。
        acc = sum(recent[-2:])
        dy.append(acc / c if c else 0.0)
    H = 20
    bins = [(-9, -0.12, "深度回调"), (-0.12, -0.08, "明显回调"),
            (-0.08, -0.04, "小幅回调"), (-0.04, -0.01, "接近高点"),
            (-0.01, 9, "创新高附近")]
    stats = {lab: {"n": 0, "up": 0} for _, _, lab in bins}
    tot = [0, 0]
    idx = {d: i for i, d in enumerate(dates)}
    for i, d in enumerate(dates):
        if i < 60 or i + H >= len(dates):
            continue
        dd = closes[i] / max(closes[i - 59:i + 1]) - 1
        fwd = closes[i + H] / closes[i] - 1
        tot[0] += 1
        tot[1] += fwd > 0
        for lo, hi, lab in bins:
            if lo <= dd < hi:
                stats[lab]["n"] += 1
                stats[lab]["up"] += fwd > 0
                break
    cur_dd = closes[-1] / max(closes[-60:]) - 1
    cur_lab = next((lab for lo, hi, lab in bins if lo <= cur_dd < hi), "接近高点")
    win = [v for v in dy[-250:] if v > 0]
    cur_dy = dy[-1]
    pct = (sum(1 for v in win if v < cur_dy) / len(win)) if win else None
    bench = bench_close.get(dates[-1])
    rel60 = None
    if bench and i >= 60:
        b0 = bench_close.get(dates[-61])
        if b0:
            rel60 = (closes[-1] / closes[-61] - 1) - (bench / b0 - 1)
    return {"dy": cur_dy, "dy_pct": pct, "dd": cur_dd, "lab": cur_lab,
            "stats": stats, "base": (tot[1] / tot[0]) if tot[0] else None,
            "rel60": rel60}


def _rate_env(con):
    """利率环境：用十年国债ETF 净值涨跌作代理（债价↑=利率↓=偏松）。
    只给方向与近段涨跌，不反推收益率水平；数据不足时返回空串。"""
    rows = con.execute(
        "SELECT close FROM stock_daily WHERE code='511260' ORDER BY d").fetchall()
    if len(rows) < 21:
        return ""
    c = [float(x[0]) for x in rows]
    m20 = c[-1] / c[-21] - 1
    m60 = c[-1] / c[-61] - 1 if len(c) > 60 else None
    if m20 > 0.005:
        tag = "偏松（债价上行）"
    elif m20 < -0.005:
        tag = "偏紧（债价下行）"
    else:
        tag = "中性"
    s = f"利率环境（十年国债ETF 代理，非收益率水平）：20日 {m20:+.1%}"
    if m60 is not None:
        s += f" / 60日 {m60:+.1%}"
    return s + f" → {tag}"


def bank_section(con):
    H = CONF["horizon"]
    try:
        bench_close = dict(con.execute(
            "SELECT d, close FROM stock_daily WHERE code='000300'").fetchall())
    except sqlite3.OperationalError:
        bench_close = {}
    cards, series = [], {}
    for code, name in BANKS.items():
        rows = con.execute(
            "SELECT d, close FROM stock_daily WHERE code=? ORDER BY d", (code,)).fetchall()
        if len(rows) < 25:
            cards.append(f'<div class="card"><div class="k">{name} {code}</div>'
                         f'<div class="u">数据不足（{len(rows)} 个交易日）</div></div>')
            continue
        closes = [float(c) for _, c in rows]
        px, prev = closes[-1], closes[-2]
        sig = _robust_sigma(closes)
        half = max(BANK_K * sig * math.sqrt(H), 0.02) if sig else 0.02
        st = _bank_stats(con, code, bench_close)
        extra = ""
        if st:
            b = (st["stats"][st["lab"]] or {})
            n_b, up_b = b.get("n", 0), b.get("up", 0)
            rate = f'{up_b / n_b:.0%}' if n_b else "—"
            base = f'{st["base"]:.0%}' if st["base"] else "—"
            pct = f'{st["dy_pct"]:.0%}' if st["dy_pct"] is not None else "—"
            rel = f'{st["rel60"]:+.1%}' if st["rel60"] is not None else "—"
            r60 = closes[-1] / closes[-61] - 1 if len(closes) > 60 else None
            _b1, _b0 = bench_close.get(rows[-1][0]), bench_close.get(rows[-61][0])
            b60 = (_b1 / _b0 - 1) if _b1 and _b0 else None
            abs60 = (f'{r60:+.1%}（沪深300 {b60:+.1%}）　' if r60 is not None and b60 is not None else '')
            extra = (f'股息率 {st["dy"]:.2%}（近 250 日 {pct} 分位）<br>'
                     f'60日 {abs60}超额 {rel}<br>'
                     f'位置：<b>{st["lab"]}</b>（距 60 日高点 {st["dd"]:+.1%}）　'
                     f'该档历史 20 日上涨 {rate}（n={n_b}，基础 {base}）<br>')
        cards.append(
            f'<div class="card"><div class="k">{name} {code}</div>'
            f'<div class="v">{px:.2f}</div>'
            f'<div class="u">昨收 {prev:.2f}　日涨跌 {px / prev - 1:+.2%}　'
            f'20日波动率 {sig:.2%}<br>{extra}'
            f'{H}日区间 {px * (1 - half):.2f}–{px * (1 + half):.2f}（±{half:.1%}）</div></div>')
        series[code] = rows[-120:]

    chart = _bank_chart(series) if series else ''
    note = ('<p class="hint" style="margin:10px 0 0">'
            '银行股不用钨价动量、也不用钨政策溢价——两者与银行盈利无因果关系。'
            '这里给的是估值位置、波动率区间，以及上方那个打了折扣的方向倾向。<br>'
            '<b>方向预测能做到什么程度</b>：在 2022-10 至 2026-12 的 958 个交易日上，'
            '自身动量（20/60 日）、相对沪深300 超额动量（20/60 日）、股息率历史分位，'
            '这四类因子的方向命中率全部低于「永远猜涨」的基础概率（54%~63%），'
            '包括改用超额收益做目标之后仍然如此。'
            '位置（距 60 日高点回撤）作符号规则会退化成「永远猜跌」，只能分档看：'
            '深度回调后 20 日上涨占比高于贴新高时约 4 个百分点，但独立事件只有几个，'
            '不足以单独当预测用，只作状态标注。<br>'
            '所以上面那行方向倾向是「三票打平 + 用该档历史胜率校准」的产物，'
            '强度上限约 3~8 个百分点，用来排序可以，用来下重注不行；每天记一条，'
            '20 个交易日后可结算真实命中。<br>'
            '<b>股息率</b> = 近一年已除权派息合计（最多计最近两期，避开半年派改制的跨期重叠）÷ 收盘价；'
            '波动率用中位数估计，避开除息造成的 4%~6% 断层'
            '（新浪日线未复权，故不提供收益率测算）。</p>')
    rate_line = _rate_env(con)
    # 方向倾向：一行一只，只给「偏多 / 中性」，不新增图表
    dir_html = ""
    try:
        import bank_direction as bdr
        ds = bdr.today(con)
        if ds:
            rows = []
            for code, o in ds.items():
                hr = f'{o["hist_rate"]:.1%}' if o["hist_rate"] is not None else "—"
                bs = f'{o["base_rate"]:.1%}' if o["base_rate"] else "—"
                tag = ('<b style="color:#c0392b">偏多</b>' if o["lean"] == "偏多"
                       else ('<b style="color:#2e7d32">偏空</b>' if o["lean"] == "偏空"
                             else '<b>中性</b>'))
                rows.append(
                    f'<div style="margin:4px 0">{o["name"]} {code} {o["px"]:.2f} → {tag}'
                    f'<span style="color:#666">（票面 位置{o["v"][0]:+d} 利率{o["v"][1]:+d} '
                    f'动量{o["v"][2]:+d}；该档历史 {bdr.H} 日上涨 {hr} vs 基础 {bs}，'
                    f'n={o["hist_n"]}）</span></div>')
            dir_html = ('<div style="margin:12px 0 0;padding:10px 12px;background:#fafafa;'
                        'border-left:3px solid #ccc;font-size:13px">'
                        f'<div style="margin-bottom:6px"><b>方向倾向（{bdr.H} 个交易日，弱信号）</b>'
                        f'{("　" + rate_line) if rate_line else ""}</div>'
                        + "".join(rows) +
                        '<div style="color:#888;margin-top:6px">'
                        '倾向由「票面方向 + 该档历史条件胜率」校准：条件胜率与基础概率'
                        '差距不足 3 个百分点记中性。样本期内「偏空」票实际多以上涨收场，'
                        '故不单独输出看跌结论。</div></div>')
    except Exception as e:
        dir_html = ''
        print("[银行方向] 跳过:", type(e).__name__, e)
    return f'<div class="grid">{"".join(cards)}</div>{dir_html}{note}{chart}'


def _bank_chart(series, w=760, h=200):
    """两只银行股归一化走势（起点=100），横轴按真实交易日等距。"""
    codes = list(series)
    if not codes:
        return ''
    n = min(len(series[c]) for c in codes)
    if n < 2:
        return ''
    data = {c: [float(v) for _, v in series[c]][-n:] for c in codes}
    dates = [d for d, _ in series[codes[0]]][-n:]
    norm = {c: [v / data[c][0] * 100 for v in data[c]] for c in codes}
    allv = [v for c in codes for v in norm[c]]
    lo, hi = min(allv), max(allv)
    pad = (hi - lo) * 0.12 or 1
    ylo, yhi = lo - pad, hi + pad
    x0, x1, y0, y1 = 46, w - 30, 14, h - 34
    def X(i): return x0 + (x1 - x0) * i / (n - 1)
    def Y(v): return y1 - (y1 - y0) * (v - ylo) / (yhi - ylo)
    colors = ["#C00000", "#2F5597"]
    grid = ""
    for k in range(4):
        v = ylo + (yhi - ylo) * k / 3
        y = Y(v)
        grid += (f'<line x1="{x0}" y1="{y:.1f}" x2="{x1}" y2="{y:.1f}" '
                 f'stroke="#eee" stroke-width="1"/>'
                 f'<text x="{x0-6}" y="{y+4:.1f}" font-size="10" fill="#999" '
                 f'text-anchor="end">{v:.0f}</text>')
    lines, legend = "", ""
    for i, c in enumerate(codes):
        pts = " ".join(f"{X(j):.1f},{Y(v):.1f}" for j, v in enumerate(norm[c]))
        lines += (f'<polyline points="{pts}" fill="none" stroke="{colors[i % 2]}" '
                  f'stroke-width="2"/>')
        legend += (f'<text x="{x0 + 150 + i * 150}" y="18" font-size="11" '
                   f'fill="{colors[i % 2]}" font-weight="700">'
                   f'{BANKS.get(c, c)} {norm[c][-1] - 100:+.1f}%</text>')
    xlab = (f'<text x="{x0}" y="{h - 8}" font-size="10" fill="#999">{dates[0]}</text>'
            f'<text x="{x1}" y="{h - 8}" font-size="10" fill="#999" '
            f'text-anchor="end">{dates[-1]}</text>')
    return (f'<svg viewBox="0 0 {w} {h}" width="100%" height="{h}" '
            f'style="display:block;margin-top:8px">{grid}{lines}{legend}{xlab}</svg>')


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
            rt = backtest.momentum_at(con, d)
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

def _series_note(m):
    """把序列口径写清楚：动量来自哪条序列、接缝在哪、β 是多少、有没有剔除脏点。"""
    try:
        import tungsten_series as ts
        from pathlib import Path as _P
        con = sqlite3.connect(_P(__file__).with_name("tungsten.db"))
        _lab, _pts, diag = ts.pick(con)
        con.close()
    except Exception:
        return ""
    if not diag or diag.get("mode") != "splice":
        return ""
    gap = diag.get("seam_gap")
    b = CONF["beta_tung"]
    d65 = (diag.get("d65") or {}).get("raw", 0) - (diag.get("d65") or {}).get("after_ratio", 0)
    return (f'动量源：65% 黑钨精矿（旧口径，至 {diag["cut"]} 前）+ 55% 钨精矿（现口径）'
            f'拼接，共 {diag["n"]} 个观测；接缝价差 {gap:+.1%}；'
            f'已剔除 65% 序列 {d65} 个抽取异常点。'
            f'β：章源 {b["002378"]:.2f} / 中钨 {b["000657"]:.2f}。')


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
        # 股价图只画最近 120 个交易日：回填 4 年后全量画会变成一条密线，且 HTML 撑到 160KB
        stock_charts += stock_chart(ser[-120:], code)
    stock_html = (f'<div class="sgrid">{stock_charts}</div>' if stock_charts
                  else '<p class="hint">尚无股价数据，运行 python fetch_stock.py 后刷新</p>')

    try:
        _bc = sqlite3.connect(DB)
        bank_html = bank_section(_bc)
        _bc.close()
    except Exception as e:
        bank_html = '<p class="hint">银行股数据缺失：%s</p>' % type(e).__name__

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
                  f'参考有效期：{CONF["horizon"]} 个交易日（区间每日重算）。<br>'
                  f'{_series_note(m)}</p>')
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
            cmp_txt = backtest._fmt_compare(r["base"], r["adapt"])
            cmp_line = (f'<div class="u" style="color:#888;font-size:12px;margin-top:4px">{cmp_txt}</div>'
                        if cmp_txt else "")
            # 全样本行：4 年 1000+ 样本，平价日动量≈0 时模型等价于「直接用昨收」，
            # 所以在统计上是这个模型能力的真实下限，最值得看。
            aa = r.get("agg_all")
            all_line = ""
            if aa and aa["n"] >= 100:
                all_line = (f'<div class="u" style="color:#444;font-size:12px;margin-top:6px">'
                            f'全样本 n={aa["n"]}（4 年，含平价日）：命中 {aa["hit_pct"]:.1%}　'
                            f'方向 {aa["dir_pct"]:.0%}　偏差 {aa["mae"]:.1%}　'
                            f'±3% 准 {aa["acc_tol_pct"]:.0%}</div>')
            bt_cards += (
                f'<div class="card"><div class="k">{name} {code}</div>'
                f'<div class="u">命中 {a["inside"]}/{a["n"]}　方向 {a["dir_ok"]}/{a["n"]}　'
                f'价格准确 {a["acc_tol"]}/{a["n"]}（±3%）　偏差 {a["mae"]:.1%}</div>'
                f'{all_line}{cmp_line}</div>')
        bt_section = (
            f'<div class="grid">{bt_cards}</div>'
            f'<p class="hint" style="margin:10px 0 0">回测 {BT_H} 交易日政策日子样本；'
            f'「价格准确」= 模型中值与远期收盘偏差 ≤3%。'
            f'政策日样本只有十几条，单独看统计意义很弱；'
            f'<b>全样本行（4 年 1000+ 条）才是可靠的参照</b>——平价日动量≈0，模型等价于「直接用昨收」，'
            f'所以那一行反映的是模型能力的真实下限。'
            f'波动率区间 K=1.15 由 4 年样本标定，命中率需与平均半宽一起看。</p>')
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
<section><h2>股价走势（近 120 个交易日，回测用 4 年数据）</h2>{stock_html}</section>
<section><h2>银行股（601398 / 601288）· 独立口径，不用钨价因子</h2>{bank_html}</section>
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
