"""
سجل دقيق لتداول القادة — من عمليات التنفيذ الحقيقية (fills) على المنصة، مش من لقطات المراكز.

كل دقيقة بنسحب كل الـ fills الجديدة لكل قائد (userFillsByTime، بالصفحات) ونجمّعها لكل
(دقيقة، عملة، نوع حركة): عدد العمليات، الكمية، القيمة، متوسط السعر الفعلي (VWAP)، أعلى/أقل سعر،
أول/آخر وقت بالميلي ثانية، نسبة أوامر Limit (Maker)، الربح المحقق، الرسوم، والمركز قبل وبعد.
  → journal/fills/YYYY-MM-DD.jsonl

وكل نص ساعة بنحفظ شموع الدقيقة للعملات اللي اتداولت (عشان نحسب أي مؤشر بعدين بدقة):
  → journal/candles_1m/COIN.csv   (t_ms,o,h,l,c,v)

المنصة بتحتفظ بآخر ~10,000 fill بس لكل حساب (عند Bobby ≈ 8 ساعات)، فلو البوت وقف أكتر من كده
بيبقى فيه فجوة — بنسجّلها في journal/fills/gaps.jsonl عشان التحليل يعرفها.
"""

import csv
import json
import os
import time
from typing import Dict, Iterable, List

FILLS_DIR = os.path.join("journal", "fills")
CANDLES_DIR = os.path.join("journal", "candles_1m")
PAGE = 2000
LAG_MS = 60_000                 # بنسيب آخر دقيقة تكمل (الـ fills أحيانًا بتظهر متأخرة ثواني)
FIRST_LOOKBACK_MS = 10 * 3600_000
CANDLE_EVERY_S = 1800
CANDLE_BACKFILL_MS = 3 * 86400_000
MAX_CANDLE_COINS = 30


def _minute_iso(ms: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M", time.gmtime(ms / 1000))


def fetch_fills(info, addr: str, start_ms: int, end_ms: int) -> List[dict]:
    """كل الـ fills في [start, end) بالترتيب، من غير تكرار (بالـ tid)."""
    out, seen, s = [], set(), start_ms
    for _ in range(50):
        page = info.post("/info", {"type": "userFillsByTime", "user": addr, "startTime": s, "endTime": end_ms - 1})
        if not page:
            break
        for f in page:
            if f["tid"] not in seen and start_ms <= f["time"] < end_ms:
                seen.add(f["tid"])
                out.append(f)
        if len(page) < PAGE:
            break
        s = max(f["time"] for f in page)    # نفس الملي ثانية ممكن يتقسم بين صفحتين → الـ tid بيمنع التكرار
    out.sort(key=lambda f: (f["time"], f["tid"]))
    return out


def aggregate(addr: str, fills: Iterable[dict]) -> List[dict]:
    rows: Dict[tuple, dict] = {}
    for f in fills:
        minute = f["time"] // 60_000 * 60_000
        key = (minute, f["coin"], f["dir"])
        sz, px = float(f["sz"]), float(f["px"])
        signed = sz if f["side"] == "B" else -sz
        r = rows.get(key)
        if r is None:
            r = rows[key] = {"leader": addr, "minute": _minute_iso(minute), "coin": f["coin"], "dir": f["dir"],
                             "t0": f["time"], "t1": f["time"], "n": 0, "sz": 0.0, "ntl": 0.0,
                             "px_min": px, "px_max": px, "maker_n": 0, "pnl": 0.0, "fee": 0.0,
                             "pos_start": float(f["startPosition"]), "pos_end": 0.0, "twap": False}
        r["t1"] = max(r["t1"], f["time"])
        r["n"] += 1
        r["sz"] += sz
        r["ntl"] += sz * px
        r["px_min"], r["px_max"] = min(r["px_min"], px), max(r["px_max"], px)
        r["maker_n"] += 0 if f.get("crossed") else 1
        r["pnl"] += float(f.get("closedPnl") or 0)
        r["fee"] += float(f.get("fee") or 0)
        r["pos_end"] = float(f["startPosition"]) + signed
        r["twap"] = r["twap"] or bool(f.get("twapId"))
    out = []
    for r in rows.values():
        r["vwap"] = r["ntl"] / r["sz"] if r["sz"] else None
        r["maker"] = round(r.pop("maker_n") / r["n"], 3)
        for k in ("sz", "pos_start", "pos_end"):
            r[k] = round(r[k], 8)
        for k in ("ntl", "pnl", "fee"):
            r[k] = round(r[k], 4)
        r["vwap"] = None if r["vwap"] is None else float(f"{r['vwap']:.6g}")
        out.append(r)
    out.sort(key=lambda r: (r["t0"], r["coin"], r["dir"]))
    return out


def _append_rows(rows: List[dict], base: str) -> None:
    by_day: Dict[str, List[dict]] = {}
    for r in rows:
        by_day.setdefault(r["minute"][:10], []).append(r)
    os.makedirs(base, exist_ok=True)
    for day, rs in by_day.items():
        with open(os.path.join(base, f"{day}.jsonl"), "a", encoding="utf-8") as fh:
            for r in rs:
                fh.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")


def poll(info, leaders: List[str], st: dict, now_ms: int, base: str = None) -> int:
    """يسجّل الـ fills الجديدة لكل قائد لحد (الدقيقة الحالية − دقيقة). بيرجّع عدد الصفوف."""
    base = base or FILLS_DIR
    cur = st.setdefault("fills_cursor", {})
    coins_seen = st.setdefault("fill_coins", {})
    end = (now_ms - LAG_MS) // 60_000 * 60_000
    total = 0
    for addr in leaders:
        start = cur.get(addr, end - FIRST_LOOKBACK_MS)
        if end <= start:
            continue
        fills = fetch_fills(info, addr, start, end)
        if addr in cur and fills and len(fills) >= 9_000 and fills[0]["time"] - start > 5 * 60_000:
            _gap(base, addr, start, fills[0]["time"])      # المنصة مسحت الأقدم قبل ما نلحقه
        rows = aggregate(addr, fills)
        _append_rows(rows, base)
        for r in rows:
            coins_seen[r["coin"]] = max(coins_seen.get(r["coin"], 0), r["t1"])
        cur[addr] = end
        total += len(rows)
    day_ago = now_ms - 86400_000
    for c in [c for c, t in coins_seen.items() if t < day_ago]:
        del coins_seen[c]
    return total


def _gap(base, addr, start, first):
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "gaps.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"leader": addr, "from": _minute_iso(start), "to": _minute_iso(first)}) + "\n")


# ───────────────────────── شموع الدقيقة ─────────────────────────

def _last_ts(path: str):
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 200))
            tail = fh.read().decode("utf-8").strip().splitlines()
        return int(tail[-1].split(",")[0]) if tail and tail[-1][:1].isdigit() else None
    except OSError:
        return None


def archive_candles(info, coins: Iterable[str], now_ms: int, base: str = None) -> int:
    """يكمّل ملف شموع الدقيقة لكل عملة (الشموع المقفولة بس). عملات HIP-3 (فيها «:») بتتسجّل باسم آمن."""
    base = base or CANDLES_DIR
    os.makedirs(base, exist_ok=True)
    added = 0
    for coin in list(coins)[:MAX_CANDLE_COINS]:
        path = os.path.join(base, coin.replace(":", "_") + ".csv")
        last = _last_ts(path)
        start = (last + 60_000) if last else now_ms - CANDLE_BACKFILL_MS
        if now_ms - start < 120_000:
            continue
        try:
            # طلب مباشر (مش دالة الـ SDK) عشان يشتغل كمان مع عملات HIP-3 زي xyz:GOLD
            raw = info.post("/info", {"type": "candleSnapshot",
                                      "req": {"coin": coin, "interval": "1m", "startTime": start, "endTime": now_ms}})
        except Exception:  # noqa: BLE001 - عملة واحدة ما توقّفش الباقي
            continue
        rows = [(int(x["t"]), x["o"], x["h"], x["l"], x["c"], x["v"]) for x in raw
                if int(x["t"]) >= start and int(x["t"]) + 60_000 <= now_ms]
        if not rows:
            continue
        new = not os.path.exists(path)
        with open(path, "a", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(["t_ms", "o", "h", "l", "c", "v"])
            w.writerows(sorted(rows))
        added += len(rows)
    return added


def step(market, books, st: dict, now: float) -> None:
    """بيتنادى كل دورة من البوت."""
    now_ms = int(now * 1000)
    poll(market.info, [b[0] for b in books], st, now_ms)
    if now - st.get("candles_ts", 0) >= CANDLE_EVERY_S:
        coins = set(st.get("fill_coins", {}))
        for b in books:
            coins |= set(b[3])
        archive_candles(market.info, sorted(coins, key=lambda c: -st.get("fill_coins", {}).get(c, 0)), now_ms)
        st["candles_ts"] = now
