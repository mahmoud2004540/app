"""
سجلّ صفقات القادة: كل ما قائد يفتح / يزوّد / يقلّل / يقفّل / يقلب مركز، بنسجّل سطر في
journal/leader_trades.jsonl فيه الحركة + حالة السوق في اللحظة دي (تغيّر السعر، RSI، مكان السعر في المدى،
الحجم، التمويل...). بعد ما يتجمّع كفاية: `python -m hlbot.journal` يطلّع تقرير «بيدخلوا امتى».
"""

import json
import os
import statistics
import sys
import time
from typing import Dict, List

PATH = os.path.join("journal", "leader_trades.jsonl")
MIN_CHANGE = 0.10        # تغيير أقل من 10% من حجم المركز = ضوضاء (القائد الآلي بيعدّل كل ثانية)
MIN_USD = 1_000          # تجاهل حركات أقل من 1000$ عند القائد


def rsi(closes: List[float], n: int = 14):
    if len(closes) <= n:
        return None
    gains = losses = 0.0
    for a, b in zip(closes[:n], closes[1:n + 1]):
        d = b - a
        gains += max(d, 0); losses += max(-d, 0)
    ag, al = gains / n, losses / n
    for a, b in zip(closes[n:], closes[n + 1:]):
        d = b - a
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    return 100.0 if al == 0 else round(100 - 100 / (1 + ag / al), 1)


def features(candles: List[tuple], u: dict) -> dict:
    """حالة السوق من شموع الساعة المقفولة (t,o,h,l,c,v) + بيانات العقد."""
    px = u.get("mid") or (candles[-1][4] if candles else 0)
    f = {"px": px, "funding_8h_pct": round(u.get("funding", 0) * 8 * 100, 4),
         "oi_usd": round(u.get("oi", 0) * px), "day_vol_usd": round(u.get("dayNtlVlm", 0))}
    if len(candles) < 30:
        return f
    c = [x[4] for x in candles]

    def ch(h):
        return round((px / c[-h - 1] - 1) * 100, 2) if len(c) > h else None

    f.update(ch1h=ch(1), ch4h=ch(4), ch24h=ch(24), ch7d=ch(168), rsi1h=rsi(c[-100:]))
    c4 = c[(len(c) - 1) % 4::4] if len(c) >= 60 else []   # إقفال كل 4 ساعات لحد آخر شمعة
    f["rsi4h"] = rsi(c4) if c4 else None
    for name, h in (("24h", 24), ("7d", 168)):
        win = candles[-h:]
        hi, lo = max(x[2] for x in win), min(x[3] for x in win)
        f[f"range_pos_{name}"] = round((px - lo) / (hi - lo) * 100, 1) if hi > lo else None
    v = [x[5] * x[4] for x in candles]
    if len(v) >= 48:
        base = statistics.mean(v[-168:-24]) if len(v) >= 72 else statistics.mean(v[:-24])
        f["vol24h_vs_avg"] = round(statistics.mean(v[-24:]) / base, 2) if base else None
    return f


def classify(prev: float, cur: float) -> str:
    if prev == 0:
        return "open"
    if cur == 0:
        return "close"
    if (prev > 0) != (cur > 0):
        return "flip"
    return "add" if abs(cur) > abs(prev) else "reduce"


def record(market, books, uni: Dict[str, dict], st: dict, now: float, path: str = PATH) -> int:
    """يقارن مراكز القادة بآخر مرة ويسجّل الحركات المهمة. أول مرة لكل قائد = لقطة بس من غير تسجيل."""
    last = st.setdefault("last_leader", {})
    rows, cache = [], {}
    for addr, _w, leq, pos, *rest in books:
        detail = rest[0] if rest else {}
        before = last.get(addr)
        last[addr] = {c: s for c, s in pos.items()}
        if before is None:
            continue
        for coin in set(before) | set(pos):
            a, b = before.get(coin, 0.0), pos.get(coin, 0.0)
            u = uni.get(coin)
            if not u or a == b:
                continue
            kind = classify(a, b)
            delta_usd = abs(b - a) * u["mid"]
            if kind in ("add", "reduce") and (abs(b - a) < MIN_CHANGE * abs(a) or delta_usd < MIN_USD):
                last[addr][coin] = a          # نخلي المرجع القديم لحد ما التغيير يتراكم
                continue
            if kind in ("open", "close") and delta_usd < MIN_USD:
                continue
            if coin not in cache:
                try:
                    cache[coin] = features(market.candles_1h(coin, 200), u)
                except Exception:  # noqa: BLE001
                    cache[coin] = features([], u)
            d = detail.get(coin, {})
            rows.append({"ts": int(now), "time": time.strftime("%Y-%m-%d %H:%M", time.gmtime(now)), "leader": addr,
                         "coin": coin, "action": kind, "side": "long" if (b or -a) > 0 else "short",
                         "size_before_pct": round(a * u["mid"] / leq * 100, 2) if leq else None,
                         "size_after_pct": round(b * u["mid"] / leq * 100, 2) if leq else None,
                         "delta_usd": round(delta_usd), "leader_entry": d.get("entryPx"),
                         "leader_upnl": round(d["upnl"]) if "upnl" in d else None,
                         "in_profit": (d["upnl"] > 0) if "upnl" in d else None,
                         "leader_lev": d.get("lev"), **cache[coin]})
    if rows:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return len(rows)


def report(path: str = PATH) -> str:
    try:
        rows = [json.loads(x) for x in open(path, encoding="utf-8") if x.strip()]
    except OSError:
        return "لسه مفيش صفقات متسجّلة."
    out = [f"📒 {len(rows)} حركة متسجّلة من القادة"]
    keys = ["ch1h", "ch4h", "ch24h", "ch7d", "rsi1h", "rsi4h", "range_pos_24h", "range_pos_7d", "vol24h_vs_avg", "funding_8h_pct"]
    for action in ("open", "add", "reduce", "close"):
        for side in ("long", "short"):
            g = [r for r in rows if r["action"] == action and r["side"] == side]
            if len(g) < 3:
                continue
            med = {k: statistics.median([r[k] for r in g if r.get(k) is not None] or [0]) for k in keys}
            prof = [r["in_profit"] for r in g if r.get("in_profit") is not None]
            out.append(f"\n{action} {side} ({len(g)}): " + ", ".join(f"{k}={v:g}" for k, v in med.items())
                       + (f", وهو كسبان {sum(prof) / len(prof):.0%}" if prof else ""))
    return "\n".join(out)


if __name__ == "__main__":
    print(report(sys.argv[1] if len(sys.argv) > 1 else PATH))
