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
from collections import Counter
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


def record(market, books, uni: Dict[str, dict], st: dict, now: float, path: str = None) -> int:
    """يقارن مراكز القادة بآخر مرة ويسجّل الحركات المهمة. أول مرة لكل قائد = لقطة بس من غير تسجيل."""
    path = path or PATH                    # وقت التشغيل مش وقت التعريف (عشان الاختبارات تقدر تغيّره)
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


# ───────────────────────── سجل مقروء (Markdown) ─────────────────────────

MD_PATH = os.path.join("journal", "TRADING_LOG.md")
LEADER_NAMES = {"0x7fdafde5cfb5465924316eced2d3715494c517d1": "BobbyBigSize",
                "0xaf0fdd39e5d92499b0ed9f68693da99c0ec1e92e": "المتداول التاني (0xaf0f…)"}
ACTION_AR = {"open": "فتح", "add": "زوّد", "reduce": "قلّل", "close": "قفل", "flip": "قلب"}
SIDE_AR = {"long": "لونج", "short": "شورت"}


def _med(g, k):
    v = [r[k] for r in g if r.get(k) is not None]
    return statistics.median(v) if v else None


def _fmt(x, suffix="", signed=False):
    if x is None:
        return "—"
    return (f"{x:+.1f}" if signed else f"{x:.0f}") + suffix


def _rule(action, side, g) -> str:
    """جملة بسيطة بتوصف امتى بيعمل الحركة دي (من الوسيط)."""
    ch24, ch7, r4, pos7 = _med(g, "ch24h"), _med(g, "ch7d"), _med(g, "rsi4h"), _med(g, "range_pos_7d")
    prof = [r["in_profit"] for r in g if r.get("in_profit") is not None]
    parts = [f"**{ACTION_AR[action]} {SIDE_AR[side]}** ({len(g)} مرة): غالبًا لما العملة"]
    if ch24 is not None and ch7 is not None:
        parts.append(f"{'طالعة' if ch24 >= 0 else 'نازلة'} {abs(ch24):.1f}% في اليوم و"
                     f"{'طالعة' if ch7 >= 0 else 'نازلة'} {abs(ch7):.1f}% في الأسبوع،")
    if r4 is not None:
        tag = " (تشبّع شراء)" if r4 >= 70 else " (تشبّع بيع)" if r4 <= 30 else ""
        parts.append(f"وRSI على الـ 4 ساعات حوالي {r4:.0f}{tag}،")
    if pos7 is not None:
        where = "قريب من أعلى سعر في الأسبوع" if pos7 >= 75 else "قريب من أقل سعر في الأسبوع" if pos7 <= 25 else "في نص مدى الأسبوع"
        parts.append(f"والسعر {where} ({pos7:.0f}%).")
    if prof and action in ("add", "reduce", "close", "flip"):
        p = sum(prof) / len(prof)
        if action == "add":
            parts.append(f"كان **{'خسران' if p < 0.5 else 'كسبان'}** في {max(p, 1 - p):.0%} من المرات"
                         + (" ← يعني بيعزّز عكس الحركة (بيزوّد وهو خسران)." if p < 0.5 else " ← يعني بيزوّد على الكسبان."))
        else:
            parts.append(f"كان كسبان في {p:.0%} من المرات" + (" ← بياخد أرباح." if p >= 0.6 else " ← بيقفل خسارة كتير."))
    return " ".join(parts)


def markdown(rows: List[dict]) -> str:
    rows = sorted(rows, key=lambda r: r["ts"])
    if not rows:
        return "# 📒 سجل طريقة تداول المحترفين\n\nلسه مفيش حركات متسجّلة.\n"
    L = ["# 📒 سجل طريقة تداول المحترفين",
         "",
         f"الفترة: **{rows[0]['time']} → {rows[-1]['time']}** (بتوقيت UTC) — **{len(rows)} حركة**. "
         "الملف ده بيتحدّث لوحده كل شوية من البوت.",
         "",
         "> الحركات الصغيرة (أقل من 10% من حجم المركز أو أقل من 1000$) مش بتتسجّل — ده ضوضاء البوت الآلي.",
         "> كل الأرقام «وسيط» (القيمة اللي في النص) — مش متوسط، عشان ما تتأثرش بحالة شاذة.",
         ""]
    for addr in sorted({r["leader"] for r in rows}, key=lambda a: -sum(r["leader"] == a for r in rows)):
        g_all = [r for r in rows if r["leader"] == addr]
        top = ", ".join(f"{c} ({n})" for c, n in Counter(r["coin"] for r in g_all).most_common(6))
        L += [f"## {LEADER_NAMES.get(addr, addr[:10] + '…')}", "",
              f"{len(g_all)} حركة. أكتر عملات بيتداولها: {top}.", "", "### امتى بيعمل إيه", ""]
        for action in ("open", "add", "reduce", "close", "flip"):
            for side in ("long", "short"):
                g = [r for r in g_all if r["action"] == action and r["side"] == side]
                if len(g) >= 3:
                    L.append("- " + _rule(action, side, g))
        L += ["", "| الحركة | العدد | تغيّر 24س | تغيّر 7 أيام | RSI ساعة | RSI 4س | مكانه في مدى الأسبوع | حجم التداول مقابل المعتاد | كان كسبان |",
              "|---|---|---|---|---|---|---|---|---|"]
        for action in ("open", "add", "reduce", "close", "flip"):
            for side in ("long", "short"):
                g = [r for r in g_all if r["action"] == action and r["side"] == side]
                if not g:
                    continue
                prof = [r["in_profit"] for r in g if r.get("in_profit") is not None]
                vr = _med(g, "vol24h_vs_avg")
                L.append(f"| {ACTION_AR[action]} {SIDE_AR[side]} | {len(g)} | {_fmt(_med(g, 'ch24h'), '%', True)} | "
                         f"{_fmt(_med(g, 'ch7d'), '%', True)} | {_fmt(_med(g, 'rsi1h'))} | {_fmt(_med(g, 'rsi4h'))} | "
                         f"{_fmt(_med(g, 'range_pos_7d'), '%')} | {('—' if vr is None else f'{vr:.1f}×')} | "
                         f"{(f'{sum(prof) / len(prof):.0%}' if prof else '—')} |")
        L.append("")
    L += ["## آخر 40 حركة", "",
          "| الوقت (UTC) | مين | العملة | الحركة | حجم المركز من رأس ماله | السعر | 24س | 7 أيام | RSI 4س | كسبان؟ |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for r in reversed(rows[-40:]):
        who = "Bobby" if r["leader"].startswith("0x7fda") else "التاني" if r["leader"].startswith("0xaf0f") else r["leader"][:6]
        ip = r.get("in_profit")
        L.append(f"| {r['time']} | {who} | {r['coin']} | {ACTION_AR.get(r['action'], r['action'])} {SIDE_AR.get(r['side'], '')} | "
                 f"{_fmt(r.get('size_before_pct'), '%', True)} ← {_fmt(r.get('size_after_pct'), '%', True)} | {r.get('px', 0):,.4g} | "
                 f"{_fmt(r.get('ch24h'), '%', True)} | {_fmt(r.get('ch7d'), '%', True)} | {_fmt(r.get('rsi4h'))} | "
                 f"{'✅' if ip else '❌' if ip is False else '—'} |")
    L += ["", "_السجل ده للتعلّم بس — مش توصية. قبل ما نعمل منه استراتيجية لازم نختبرها على بيانات سنين._", ""]
    return "\n".join(L)


def write_markdown(path: str = None, md_path: str = None) -> None:
    path, md_path = path or PATH, md_path or MD_PATH
    try:
        rows = [json.loads(x) for x in open(path, encoding="utf-8") if x.strip()]
    except OSError:
        rows = []
    text = markdown(rows)
    try:
        if open(md_path, encoding="utf-8").read() == text:
            return
    except OSError:
        pass
    os.makedirs(os.path.dirname(md_path) or ".", exist_ok=True)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(text)
