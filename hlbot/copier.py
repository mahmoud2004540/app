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


def _allowed_dexes(market) -> List[str]:
    if C.MARKETS == "crypto":
        return [""]
    names = market.dex_names()
    if C.MARKETS == "all":
        return names
    want = {x.strip() for x in C.MARKETS.split(",")}
    return [""] + [d for d in names[1:] if d in want]


def active_dexes(market, st: dict, now: float, my_addr: Optional[str] = None) -> Dict[str, List[str]]:
    """{عنوان: [الأسواق اللي فيها رصيد أو مراكز]} للقادة ولحسابك — بنعيد الفحص كل ساعة (كل سوق = طلب)."""
    cache = st.get("dexes") or {}
    addrs = [a for a, _ in C.LEADERS] + ([my_addr] if my_addr else [])
    if now - st.get("dexes_ts", 0) < C.DEX_SCAN_S and all(a in cache for a in addrs):
        return cache
    allowed = _allowed_dexes(market)
    out = {}
    for addr in addrs:
        used = [""]
        for dex in allowed[1:]:
            try:
                s = market.info.user_state(addr, dex)
            except Exception:  # noqa: BLE001
                continue
            if float(s["marginSummary"]["accountValue"]) > 0 or s["assetPositions"]:
                used.append(dex)
        out[addr] = used
    st["dexes"], st["dexes_ts"] = out, now
    return out


def all_dexes(dex_map: Dict[str, List[str]]) -> List[str]:
    seen = [""]
    for lst in dex_map.values():
        seen += [d for d in lst if d not in seen]
    return seen


def leader_books(market, dex_map: Optional[Dict[str, List[str]]] = None) -> List[tuple]:
    """[(عنوان، نصيبه من رأس مالك، رأس ماله كله، {coin: szi}، تفاصيل)] لكل قائد — في كل الأسواق اللي شغال فيها."""
    from .exchange import account_equity
    books = []
    for addr, w in C.LEADERS:
        dexes = (dex_map or {}).get(addr, [""])
        live = []
        for dex in dexes:
            live += [p["position"] for p in market.info.user_state(addr, dex)["assetPositions"]
                     if float(p["position"]["szi"]) != 0]
        eq = account_equity(market.info, addr, dexes)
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
    dex_map = active_dexes(market, st, now, getattr(trader, "address", None))
    uni = market.universe(all_dexes(dex_map))
    mids = {c: u["mid"] for c, u in uni.items()}
    books = leader_books(market, dex_map)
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

    # رسالة على كل تغيير في أي مركز عندك، مهما كان صغير (بنقارن الكمية مش القيمة، عشان حركة السعر ما تبعتش رسايل)
    last_sz = st.setdefault("last_sz", {})
    first_run = not last_sz and not st.get("last_sz_init")
    st["last_sz_init"] = True
    changes = []
    for coin in sorted(set(mine) | set(last_sz)):
        a, b = last_sz.get(coin, 0.0), mine.get(coin, 0.0)
        if first_run or abs(b - a) <= 1e-12:
            continue
        px = mids.get(coin, 0)
        if b == 0:
            changes.append(f"✅ {coin}: اتقفل المركز ({'لونج' if a > 0 else 'شورت'} {_fmt_usd(abs(a) * px)}) بسعر ≈ {px:,.6g}")
        elif a != 0 and (a > 0) != (b > 0):
            changes.append(f"🔄 {coin}: اتقلب لـ {'لونج' if b > 0 else 'شورت'} {_fmt_usd(abs(b) * px)} بسعر ≈ {px:,.6g}")
        else:
            verb = "فتح" if a == 0 else ("زوّد" if abs(b) > abs(a) else "قلّل")
            changes.append(f"{'🟢' if b > 0 else '🔴'} {coin}: {verb} {'لونج' if b > 0 else 'شورت'} "
                           f"{_fmt_usd(abs(b - a) * px)} بسعر ≈ {px:,.6g} ← المركز دلوقتي {_fmt_usd(abs(b) * px)} "
                           f"({abs(b) * px / max(my_eq, 1e-9):.0%} من رصيدك)")
    if changes:
        msgs.append("📣 اتنفّذ على حسابك:\n" + "\n".join(changes) + f"\n💰 رصيدك: {my_eq:,.2f}$")
    st["last_sz"] = {c: s for c, s in mine.items()}
    st["last_pos"] = {c: round(s * mids.get(c, 0), 2) for c, s in mine.items()}

    # رصيد اتغيّر فجأة (إيداع / سحب / حركة كبيرة) — أكتر من 10% بين دورتين
    prev = st.get("last_eq")
    if prev and abs(my_eq - prev) / prev >= 0.10:
        msgs.append(f"💰 رصيدك اتغيّر فجأة: {prev:,.2f}$ ← {my_eq:,.2f}$ "
                    f"({'إيداع؟ البوت هيكبّر الصفقات بنفس النسب' if my_eq > prev else 'سحب أو خسارة — البوت هيصغّر الصفقات بنفس النسب'})")
    st["last_eq"] = my_eq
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
        trader.set_leverage(coin, min(C.MAX_LEVERAGE, int(u.get("maxLeverage", 1))), bool(u.get("onlyIsolated")))
        if getattr(trader, "last_error", None):
            return _report_error(st, coin, trader.last_error, now)   # ما نفتحش من غير رافعة مضبوطة
        st["lev_set"].append(coin)
    notes = []
    waited = now - since
    if waited > 5 * 60 and not (o and o.get("noted")):
        notes.append(f"⏳ {coin}: أمر {'شراء' if is_buy else 'بيع'} {_fmt_usd(sz * mid)} مستني التنفيذ من {waited / 60:.0f} دقيقة "
                     f"(بيتنفّذ بسعر السوق بعد {C.TAKER_FALLBACK_MIN:.0f} دقايق)")
    if waited > C.TAKER_FALLBACK_MIN * 60:                  # متأخرين عن القائد → بسعر السوق
        px = round_px(mid * (1.005 if is_buy else 0.995), szd)
        oid = trader.limit(coin, is_buy, sz, px, reduce_only=reduce_only, post_only=False)
        notes.append(f"⚡ {coin}: اتنفّذ بسعر السوق بعد {waited / 60:.0f} دقيقة من غير ما أمر الـ Limit يتنفّذ")
    else:
        bid, ask = market.best_bid_ask(coin)
        oid = trader.limit(coin, is_buy, sz, round_px(bid if is_buy else ask, szd), reduce_only=reduce_only)
    if oid:
        st["orders"][coin] = {"oid": oid, "ts": now, "since": since, "is_buy": is_buy, "sz": sz,
                              "noted": bool((o and o.get("noted")) or notes)}
        st.setdefault("errors", {}).pop(coin, None)
        return notes
    st["orders"].pop(coin, None)
    return notes + _report_error(st, coin, getattr(trader, "last_error", None), now)


# رفض عادي ومتوقع (أمر Limit كان هيتنفّذ فورًا، أو IOC ما لقاش سعر) → بنعيد المحاولة الدورة الجاية من غير إزعاج
_EXPECTED = ("post only", "immediately match", "could not immediately")


def _report_error(st: dict, coin: str, err: Optional[str], now: float) -> List[str]:
    """رسالة لما المنصة ترفض أمر لسبب حقيقي (هامش مش كفاية، حجم غلط…) — مرة في الساعة لكل عملة."""
    if not err or any(x in str(err).lower() for x in _EXPECTED):
        return []
    errs = st.setdefault("errors", {})
    last = errs.get(coin)
    errs[coin] = {"ts": last["ts"] if last and now - last["ts"] < 3600 else now, "err": str(err)[:200]}
    if last and now - last["ts"] < 3600:
        return []
    return [f"⚠️ {coin}: المنصة رفضت الأمر — {str(err)[:200]}. البوت هيحاول تاني كل دقيقة."]


def plan(market, reader, st) -> str:
    """الأوامر اللي البوت هيعملها على حسابك الحقيقي دلوقتي — من غير أي تنفيذ (للمراجعة قبل أي تغيير)."""
    now = time.time()
    dex_map = active_dexes(market, st, now, getattr(reader, "address", None))
    dexes = all_dexes(dex_map)
    uni = market.universe(dexes)
    mids = {c: u["mid"] for c, u in uni.items()}
    books = leader_books(market, dex_map)
    eq = reader.account_value()
    mine = {c: p["szi"] for c, p in reader.positions().items()}
    tg = {} if st.get("flatten") else targets(books, eq, mids)
    lines = [f"🧪 خطة (من غير تنفيذ) — رصيدك {eq:,.2f}$ | الأسواق: " + ", ".join(d or "crypto" for d in dexes)]
    for addr, w, leq, lpos, *_ in books:
        lines.append(f"  {NAMES.get(addr, addr[:8])}: رأس ماله {leq / 1e6:,.2f}M$ في {', '.join(d or 'crypto' for d in dex_map.get(addr, ['']))}"
                     f" | {len(lpos)} مركز | نصيبه {w:.0%}")
    before = sum(abs(s) * mids.get(c, 0) for c, s in mine.items())
    after = sum(abs(t) * mids.get(c, 0) for c, t in tg.items())
    lines.append(f"الرافعة: دلوقتي {before / eq if eq else 0:.2f}× ← بعد النسخ {after / eq if eq else 0:.2f}×")
    for coin in sorted(set(tg) | set(mine), key=lambda c: -abs((tg.get(c, 0) or mine.get(c, 0)) * mids.get(c, 0))):
        u = uni.get(coin)
        if not u:
            lines.append(f"• {coin}: ⚠️ مش لاقي العقد في الأسواق المفتوحة")
            continue
        t, cur, mid = tg.get(coin, 0.0), mine.get(coin, 0.0), u["mid"]
        diff = t - cur
        need = abs(diff) * mid >= C.MIN_ORDER_USD and (t == 0 or abs(diff) >= C.REBALANCE_MIN_FRAC * abs(t))
        need = need or (t == 0 and cur != 0)
        if not t and not cur:
            continue
        flip = cur != 0 and t != 0 and (t > 0) != (cur > 0)
        act = "—  (الفرق صغير، مفيش أمر)" if not need else (
            f"{'شراء' if diff > 0 else 'بيع'} {abs(cur if flip else diff) * mid:,.2f}$"
            + (" (قفل بس)" if cur and (diff > 0) != (cur > 0) else "") + (" ← بعدها يفتح العكس" if flip else ""))
        extra = " | Isolated بس" if u.get("onlyIsolated") else ""
        lines.append(f"• {coin}: عندك {cur * mid:+,.2f}$ ← الهدف {t * mid:+,.2f}$ → {act}{extra}")
    return "\n".join(lines)


def status_text(market, trader, st, dry_capital: float = 100.0) -> str:
    dex_map = active_dexes(market, st, time.time(), getattr(trader, "address", None))
    uni = market.universe(all_dexes(dex_map))
    mids = {c: u["mid"] for c, u in uni.items()}
    books = leader_books(market, dex_map)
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
