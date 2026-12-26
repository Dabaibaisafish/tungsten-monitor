# -*- coding: utf-8 -*-
"""钨价序列层：统一取数、清洗、动量计算。

为什么需要单独一层：
  从往期文章正则抽取的报价会混进错数（比如 65% 黑钨精矿某天抽成 30.0，
  而同期 55% 是 36.5，品种比价跌破 1 显然不对）。这种脏点会让 10 日动量
  出现 -57%~+128% 的假波动，直接把模型中心点打飞。
  所以所有动量计算必须经过 sanitize()，模型和回测共用同一份清洗结果，
  避免「看板一个数、回测另一个数」。

清洗三道：
  1. 往返剔除：某点相对前后都反向大幅偏离、且前后两点本身接近 → 判为抽错
  2. 品种比价：同日 ±10 天内若 55% 有报价，65%/55% 必须落在 [0.95, 1.30]
  3. 动量截断：计算结果再 winsorize 到 ±MOM_CAP，防止极端值外推
"""
import datetime as dt
import sqlite3

SERIES = ("黑钨精矿65%", "钨精矿55%")   # 优先级：国标一级黑钨精矿在前
MOM_CAP = 0.25        # 动量截断上限（±25%）
RATIO_LO, RATIO_HI = 0.95, 1.30
MAX_AGE_DAYS = 14     # 序列最新点超过这么久就算过期，降级用备用序列


def load(con, item):
    return [(d, float(m)) for d, m in
            con.execute("SELECT d, mid FROM price WHERE item=? AND mid IS NOT NULL ORDER BY d", (item,))]


def _round_trip(points):
    """往返剔除：跳出去又跳回来，说明中间那个点是抽错的。"""
    keep = list(points)
    changed = True
    guard = 0
    while changed and guard < 50:
        changed = False
        guard += 1
        for i in range(1, len(keep) - 1):
            a, b, c = keep[i - 1][1], keep[i][1], keep[i + 1][1]
            if a <= 0 or b <= 0:
                continue
            if abs(c / a - 1) < 0.10:                 # 前后两点本身差不多
                if b / a - 1 < -0.12 and c / b - 1 > 0.12:
                    del keep[i]; changed = True; break
                if b / a - 1 > 0.12 and c / b - 1 < -0.12:
                    del keep[i]; changed = True; break
    return keep


def _grade_ratio(points, ref55):
    """品种比价：同日附近 55% 报价作参照，比值离谱的剔除。"""
    if not ref55:
        return points
    keep, dropped = [], []
    for d, v in points:
        day = dt.date.fromisoformat(d)
        near = [(dd, vv) for dd, vv in ref55
                if abs((dt.date.fromisoformat(dd) - day).days) <= 10]
        if near:
            dd, vv = min(near, key=lambda x: abs((dt.date.fromisoformat(x[0]) - day).days))
            r = v / vv
            if not (RATIO_LO <= r <= RATIO_HI):
                dropped.append((d, v, dd, vv, r))
                continue
        keep.append((d, v))
    return keep, dropped


def sanitize(con, item="黑钨精矿65%"):
    """返回 (清洗后序列, 诊断信息)。"""
    raw = load(con, item)
    p1 = _round_trip(raw)
    ref55 = load(con, "钨精矿55%") if item != "钨精矿55%" else []
    if item != "钨精矿55%":
        p2, dropped = _grade_ratio(p1, ref55)
    else:
        p2, dropped = p1, []
    diag = {"raw": len(raw), "after_roundtrip": len(p1),
            "after_ratio": len(p2), "dropped_ratio": dropped}
    return p2, diag


def primary(con):
    """主序列：65% 旧口径 + 55% 新口径拼接成一条连续序列。

    依据（2026-12-24 实测）：
      - 两个品种在 2026-10/11 的月均价之比为 0.946 / 0.989，属同一价格水平，
        不存在「65% 比 55% 贵一成多」的品种溢价；
      - 65% 的最后干净点 2026-10-19（30.0）与 55% 的首点 2026-10-22（31.0）
        相差 +3.3%，接缝平滑；
      - 65% 自 2026-11-25 后不再出现在日报里（市场改报 55%），若不拼接，
        序列会永久断更。
    所以：55% 起点之前用 65%，之后一律用 55%，绝不跨品种取比值。
    """
    p65, d65 = sanitize(con, "黑钨精矿65%")
    p55, d55 = sanitize(con, "钨精矿55%")
    if not p55:
        return p65, {"mode": "only65", "n": len(p65), "d65": d65, "d55": d55}
    if not p65:
        return p55, {"mode": "only55", "n": len(p55), "d65": d65, "d55": d55}
    cut = p55[0][0]
    head = [(d, v) for d, v in p65 if d < cut]
    seam = (head[-1][1] if head else None, p55[0][1])
    pts = head + p55
    return pts, {"mode": "splice", "n": len(pts), "cut": cut,
                 "head_n": len(head), "tail_n": len(p55), "seam": seam,
                 "seam_gap": (seam[1] / seam[0] - 1) if seam[0] else None,
                 "d65": d65, "d55": d55}


def pick(con, today=None, max_age=MAX_AGE_DAYS):
    """返回 (品种标签, 主序列, 诊断)。主序列 = 65% 旧口径 + 55% 新口径拼接。

    只保留一个入口，模型、回测、看板、机器人全部走这里，
    避免「日报用一条序列、回测用另一条」的数字打架。
    """
    today = today or dt.date.today()
    pts, diag = primary(con)
    if not pts:
        return None, [], diag
    last_d, last_v = pts[-1]
    age = (today - dt.date.fromisoformat(last_d)).days
    diag = dict(diag, last=(last_d, last_v), age=age, stale=age > max_age)
    label = "65%黑钨精矿(旧)+55%钨精矿(新)" if diag.get("mode") == "splice" else "钨价拼接序列"
    return label, pts, diag


def momentum(points, day, window=10, cap=MOM_CAP):
    """截至 day 的动量（%），口径与 model.tung_momentum 一致：最新值 / window 日前最近值 - 1。"""
    past = [(d, v) for d, v in points if d <= day]
    if len(past) < 2:
        return 0.0
    latest = past[-1][1]
    cut = (dt.date.fromisoformat(day) - dt.timedelta(days=window)).isoformat()
    base_list = [v for d, v in past if d <= cut]
    base = base_list[-1] if base_list else past[0][1]
    if not base:
        return 0.0
    m = latest / base - 1
    return max(-cap, min(cap, m))


if __name__ == "__main__":
    con = sqlite3.connect(__import__("pathlib").Path(__file__).with_name("tungsten.db"))
    item, pts, info = pick(con)
    for k, v in info.items():
        print(f"{k}: {v}")
    print(f"\n选用 {item}，清洗后 {len(pts)} 点，{pts[0][0]} ~ {pts[-1][0]}")
    dm = [momentum(pts, d) for d, _ in pts]
    nz = [m for m in dm if abs(m) > 1e-9]
    nz.sort()
    if nz:
        print(f"动量非零 {len(nz)} 个，分位 最小{nz[0]:+.1%} 中位{nz[len(nz)//2]:+.1%} 最大{nz[-1]:+.1%}")
    con.close()
