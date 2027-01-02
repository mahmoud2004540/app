"""
إعدادات بوت النسخ على Hyperliquid — بيمشي ورا محفظة «القائد» بنفس النسب من رأس مالك.

متغيّرات البيئة بتتجاوز القيم دي.
"""

import os


def _f(name, default):
    # متغيّر فاضي (زي vars.X على GitHub لما مش متحدّد) = القيمة الافتراضية
    v = os.environ.get(name, "").strip()
    return float(v) if v else float(default)


# القائد: BobbyBigSize — المتداول رقم 1 على Hyperliquid (+199M$ من أكتوبر 2024)
LEADER = os.environ.get("HL_LEADER", "").strip() or "0x7fdafde5cfb5465924316eced2d3715494c517d1"
# القادة اللي بننسخهم ونصيب كل واحد من رأس مالك: "عنوان:نسبة,عنوان:نسبة"
# التاني (0xaf0f…) اختيار من تحليل الترتيب: +26M$ من مايو 2024، 74% من شهوره كسبانة، أكبر نزول 9% من أرباحه.
def _leaders(raw):
    out = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        addr, _, w = part.partition(":")
        out.append((addr.strip().lower(), float(w) if w.strip() else 1.0))
    tot = sum(w for _, w in out) or 1.0
    return [(a, w / tot) for a, w in out]


LEADERS = _leaders(os.environ.get("HL_LEADERS", "").strip()
                   or f"{LEADER}:0.5,0xaf0fdd39e5d92499b0ed9f68693da99c0ec1e92e:0.5")
# الأسواق: "all" = كل حاجة (كريبتو + أسهم وسلع HIP-3 زي xyz)، "crypto" = السوق الأساسي بس، أو قايمة "xyz,flx"
MARKETS = (os.environ.get("HL_MARKETS", "").strip() or "all").lower()
DEX_SCAN_S = 3600          # كل قد إيه ندوّر على أسواق جديدة القادة شغالين فيها
# نسبة النسخ: 1.0 = نفس نسبة كل مركز من رأس المال بالظبط (اختيار المستخدم: 100%)
COPY_SCALE = _f("HL_COPY_SCALE", 1.0)
# أقل أمر بتقبله المنصة (قيمة الصفقة)
MIN_ORDER_USD = 10.0
# ما نعدّلش مركز إلا لو الفرق عن الهدف ≥ 10$ و ≥ 10% من الهدف (عشان ما نلفّش على فروق صغيرة)
REBALANCE_MIN_FRAC = _f("HL_REBALANCE_MIN_FRAC", 0.10)
# أوامر Limit (Maker) زي القائد؛ لو ما اتنفّذتش في المدة دي → بسعر السوق عشان ما نتأخرش عنه
TAKER_FALLBACK_MIN = _f("HL_TAKER_FALLBACK_MIN", 10)
REQUOTE_SEC = _f("HL_REQUOTE_SEC", 90)        # إعادة تسعير أمر الـ Limit لو ما اتنفّذش
MAX_LEVERAGE = int(_f("HL_MAX_LEVERAGE", 20)) # رافعة Cross لكل عملة (القائد بيستخدم لحد 30×)
STATE_PATH = os.path.join("journal", "hl_state.json")
