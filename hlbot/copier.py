"""
بوت النسخ: كل دورة يخلّي حسابك نفس صورة حساب القائد (BobbyBigSize) بنسبة رأس مالك.

لكل عملة: الهدف = مركز القائد × (رصيدك ÷ رصيده) × COPY_SCALE.
  - القائد فتح / زوّد → بنفتح / نزوّد.   القائد قفّل جزء / الكل → بنقفّل نفس النسبة.
  - التنفيذ زي القائد: أوامر Limit (post-only → Maker) عند أفضل سعر، وبنعيد التسعير لو ما اتنفّذتش،
    وبعد TAKER_FALLBACK_MIN دقيقة بسعر السوق عشان ما نفضلش متأخرين عنه.
  - مراكز أقل من أقل أمر على المنصة (10$) بعد التحويل بتتجاهل.
  - من غير وقف خسارة — زي القائد بالظبط. «وقف البوت» = ما يفتحش/يزوّدش (لكن يقفّل ورا القائد)،
    و«اقفل الكل» = يقفّل كل المراكز.
الدوال بتاخد market و trader من بره عشان تتختبر من غير شبكة.
"""

import json
import os
import time
from typing import Dict, List, Optional

from . import config as C
from . import fills_log
from . import journal as trade_journal
from .exchange import round_px, round_sz


def load_state(path: str = C.STATE_PATH) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, json.JSONDecodeError):
        st = {}
    for k, v in (("killed", False), ("flatten", False), ("orders", {}), ("lev_set", []), ("last_pos", {}),
                 ("last_leader", {})):
        st.setdefault(k, v)
    return st


def save_state(st: dict, path: str = C.STATE_PATH) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1, sort_keys=True)


def leader_books(market) -> List[tuple]:
    """[(عنوان، نصيبه من رأس مالك، رصيده، {coin: szi})] لكل قائد."""
    books = []
    for addr, w in C.LEADERS:
        s = market.info.user_state(addr)
        eq = float(s["marginSummary"]["accountValue"])
        live = [p["position"] for p in s["assetPositions"] if float(p["position"]["szi"]) != 0]
        books.append((addr, w, eq, {p["coin"]: float(p["szi"]) for p in live},
                      {p["coin"]: {"entryPx": float(p.get("entryPx") or 0), "upnl": float(p.get("unrealizedPnl") or 0),
                                   "lev": (p.get("leverage") or {}).get("value")} for p in live}))
    return books


def targets(books: List[tuple], my_eq: float, mids: Dict[str, float]) -> Dict[str, float]:
    """الكمية المستهدفة لكل عملة (موجب لونج / سالب شورت): مجموع مراكز القادة، كل واحد بنسبة
    (نصيبه من رصيدك ÷ رصيده). بعد الجمع: أقل من 10$ = صفر."""
    raw: Dict[str, float] = {}
    for _addr, w, leq, pos, *_ in books:
        if leq <= 0:
            continue
        ratio = my_eq * w / leq * C.COPY_SCALE
        for coin, szi in pos.items():
            raw[coin] = raw.get(coin, 0.0) + szi * ratio
    out = {}
    for coin, t in raw.items():
        px = mids.get(coin) or 0
        out[coin] = t if px and abs(t) * px >= C.MIN_ORDER_USD else 0.0
    return out


NAMES = {"0x7fdafde5cfb5465924316eced2d3715494c517d1": "BobbyBigSize",
         "0xaf0fdd39e5d92499b0ed9f68693da99c0ec1e92e": "0xaf0f (رقم 2)"}


def _fmt_usd(x: float) -> str:
    return f"{x:,.0f}$" if abs(x) >= 100 else f"{x:,.2f}$"


def step(market, trader, st: dict, now: Optional[float] = None, dry_capital: float = 100.0) -> List[str]:
    """دورة واحدة. trader=None → قراءة بس: بنبلّغ بالمراكز اللي كان البوت هيمسكها من غير أوامر."""
    now = now or time.time()
    msgs: List[str] = []
    uni = market.universe()
    mids = {c: u["mid"] for c, u in uni.items()}
    books = leader_books(market)
    try:  # سجلّ صفقات القادة + حالة السوق وقتها (لبناء استراتيجية مننا بعدين)
        trade_journal.record(market, books, uni, st, now)
    except Exception as exc:  # noqa: BLE001 - السجل ما يوقّفش النسخ
        print("journal", exc)
    try:  # السجل الدقيق: كل عمليات التنفيذ الحقيقية + شموع الدقيقة
        fills_log.step(market, books, st, now)
    except Exception as exc:  # noqa: BLE001
        print("fills", exc)

    if trader is None:
        tg = targets(books, dry_capital, mids)
        snap = {c: round(t * mids[c]) for c, t in tg.items() if t}
        shape = sorted(f"{c}:{'L' if v > 0 else 'S'}" for c, v in snap.items())   # بنبلّغ بس لو مركز اتفتح/اتقفل/انقلب
        if shape != st.get("last_dry"):
            st["last_dry"] = shape
            lines = [f"👀 من غير مفتاح API (مفيش أوامر) — لو رصيدك {dry_capital:.0f}$ كان البوت هيمسك:"]
            for c, v in sorted(snap.items(), key=lambda kv: -abs(kv[1])):
                lines.append(f"• {c} {'لونج 🟢' if v > 0 else 'شورت 🔴'} {_fmt_usd(abs(v))}")
            msgs.append("\n".join(lines) if snap else lines[0] + " ولا مركز.")
        return msgs

    my_eq = trader.account_value()
    mine = {c: p["szi"] for c, p in trader.positions().items()}
    resting = {o["oid"]: o for o in trader.open_orders()}
    # أوامر مش متسجّلة عندنا (مثلًا بعد إعادة تشغيل الجهاز) → نلغيها عشان ما يبقاش فيه أوامر مكرّرة
    known = {v["oid"] for v in st["orders"].values()}
    for oid, o in list(resting.items()):
        if oid not in known:
            trader.cancel(o["coin"], oid)
            resting.pop(oid)
    tg = {} if st["flatten"] else targets(books, my_eq, mids)

    for coin in sorted(set(tg) | set(mine) | set(st["orders"])):
        try:
            msgs += _sync_coin(market, trader, st, coin, tg.get(coin, 0.0), mine.get(coin, 0.0), uni.get(coin), resting, now)
        except Exception as exc:  # noqa: BLE001 - عملة واحدة ما توقّفش الباقي
            msgs.append(f"⚠️ {coin}: {exc}")

    # رسالة لما مركز عندك يتغيّر بشكل ملحوظ (فتح / قفل / تغيّر ≥ 20%)
    now_pos = {c: round(s * mids.get(c, 0), 2) for c, s in mine.items()}
    for coin in sorted(set(now_pos) | set(st["last_pos"])):
        a, b = st["last_pos"].get(coin, 0.0), now_pos.get(coin, 0.0)
        if (a == 0) != (b == 0) or (a and b and (a > 0) != (b > 0)) or (a and abs(b - a) / abs(a) >= 0.2):
            if b == 0:
                msgs.append(f"✅ {coin}: اتقفل المركز (ورا القائد)")
            else:
                verb = "فتح" if a == 0 else ("زوّد" if abs(b) > abs(a) else "قلّل")
                msgs.append(f"{'🟢' if b > 0 else '🔴'} {coin}: {verb} — {'لونج' if b > 0 else 'شورت'} {_fmt_usd(abs(b))} "
                            f"({abs(b) / max(my_eq, 1e-9):.0%} من رصيدك، ورا القادة)")
    st["last_pos"] = now_pos
    return msgs


def _sync_coin(market, trader, st, coin, target, cur, u, resting, now) -> List[str]:
    if not u or not u["mid"]:
        return []
    szd, mid = u["szDecimals"], u["mid"]
    o = st["orders"].get(coin)
    if o and o["oid"] not in resting:                       # الأمر اتنفّذ أو اترفض → نحسب من جديد
        o = st["orders"].pop(coin)
    if st["killed"] and abs(target) > abs(cur) and (cur == 0 or (target > 0) == (cur > 0)):
        target = cur                                       # البوت موقوف: ما نفتحش ولا نزوّد
    diff = target - cur
    need = abs(diff) * mid >= C.MIN_ORDER_USD and (target == 0 or abs(diff) >= C.REBALANCE_MIN_FRAC * abs(target))
    if target == 0 and cur != 0:
        need = True                                        # القائد قفّل → نقفّل حتى لو المبلغ صغير
    if not need:
        if o:
            trader.cancel(coin, o["oid"]); st["orders"].pop(coin, None)
        return []
    flipping = cur != 0 and target != 0 and (target > 0) != (cur > 0)
    is_buy = diff > 0
    reduce_only = cur != 0 and ((diff > 0) != (cur > 0))
    sz = abs(cur) if flipping else abs(diff)                # انقلاب: نقفّل الأول، والدورة الجاية نفتح العكس
    sz = round_sz(sz, szd)
    if sz <= 0:
        return []
    if o:
        same = o["is_buy"] == is_buy and abs(o["sz"] - sz) / max(sz, 1e-12) < 0.05
        if same and now - o["ts"] < C.REQUOTE_SEC:
            return []                                       # مستني التنفيذ
        trader.cancel(coin, o["oid"])
    since = o["since"] if o and o["is_buy"] == is_buy else now
    if not reduce_only and coin not in st["lev_set"]:
        trader.set_leverage(coin, min(C.MAX_LEVERAGE, int(u.get("maxLeverage", 1))))
        st["lev_set"].append(coin)
    if now - since > C.TAKER_FALLBACK_MIN * 60:             # متأخرين عن القائد → بسعر السوق
        px = round_px(mid * (1.005 if is_buy else 0.995), szd)
        oid = trader.limit(coin, is_buy, sz, px, reduce_only=reduce_only, post_only=False)
    else:
        bid, ask = market.best_bid_ask(coin)
        oid = trader.limit(coin, is_buy, sz, round_px(bid if is_buy else ask, szd), reduce_only=reduce_only)
    if oid:
        st["orders"][coin] = {"oid": oid, "ts": now, "since": since, "is_buy": is_buy, "sz": sz}
    else:
        st["orders"].pop(coin, None)
    return []


def status_text(market, trader, st, dry_capital: float = 100.0) -> str:
    uni = market.universe()
    mids = {c: u["mid"] for c, u in uni.items()}
    books = leader_books(market)
    lines = [f"📊 بوت النسخ — بيمشي ورا {len(books)} متداولين (نسبة {C.COPY_SCALE:.0%})"]
    for addr, w, leq, lpos, *_ in books:
        lev = sum(abs(sz) * mids.get(c, 0) for c, sz in lpos.items()) / leq if leq else 0
        name = NAMES.get(addr, addr[:8] + "…")
        lines.append(f"• {name}: {w:.0%} من رأس مالك | رصيده {leq / 1e6:,.1f}M$ | {len(lpos)} مركز | رافعة {lev:.1f}×")
    if trader is None:
        lines.append("⚠️ لسه مفيش مفتاح API — البوت بيقرا بس ومش بيفتح صفقات.")
        eq, mine = dry_capital, {}
    else:
        eq = trader.account_value()
        mine = {c: p["szi"] for c, p in trader.positions().items()}
        lines.append(f"رصيدك: {eq:,.2f}$")
    tg = targets(books, eq, mids)
    for coin in sorted(set(tg) | set(mine), key=lambda c: -abs(tg.get(c, 0) * mids.get(c, 0))):
        t, m = tg.get(coin, 0) * mids.get(coin, 0), mine.get(coin, 0) * mids.get(coin, 0)
        if not t and not m:
            continue
        lines.append(f"• {coin}: الهدف {'لونج' if t > 0 else 'شورت' if t < 0 else '—'} {_fmt_usd(abs(t))}"
                     + (f" | عندك {_fmt_usd(abs(m))}" if trader else ""))
    lines.append("⛔ موقوف (ما بيفتحش ولا بيزوّد)" if st["killed"] else "✅ شغال")
    return "\n".join(lines)
