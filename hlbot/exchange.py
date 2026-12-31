"""
الاتصال بـ Hyperliquid: قراءة السوق (علنية) + التنفيذ بمحفظة API (توقيع بالـ SDK الرسمي).

محفظة API بتفتح وتقفل صفقات بس — ما تقدرش تسحب فلوس. المفاتيح من متغيّرات البيئة:
  HL_ACCOUNT_ADDRESS  = عنوان حسابك الرئيسي (اللي فيه الـ USDC)
  HL_API_PRIVATE_KEY  = المفتاح الخاص لمحفظة الـ API (من صفحة API على Hyperliquid)
من غير المفتاحين: وضع «قراءة بس» (DryRun) — بيحسب كل حاجة ويبعت إيه اللي كان هيعمله من غير أوامر.
"""

import math
import os
import time
from typing import Dict, List, Optional

from hyperliquid.info import Info
from hyperliquid.utils import constants


def round_px(px: float, sz_decimals: int) -> float:
    """قواعد Hyperliquid للعقود: ≤ 5 أرقام معنوية و ≤ (6 - szDecimals) خانة عشرية."""
    if px <= 0:
        return px
    sig = float(f"{px:.5g}")
    return round(sig, max(0, 6 - sz_decimals))


def round_sz(sz: float, sz_decimals: int) -> float:
    f = 10 ** sz_decimals
    return math.floor(sz * f + 1e-9) / f


class Market:
    """بيانات السوق العلنية."""

    def __init__(self, base_url: str = constants.MAINNET_API_URL):
        self.info = Info(base_url, skip_ws=True)
        self._meta = None

    def universe(self) -> Dict[str, dict]:
        """{coin: {szDecimals, maxLeverage, dayNtlVlm, mid}} للعقود الشغالة."""
        meta, ctxs = self.info.meta_and_asset_ctxs()
        out = {}
        for u, c in zip(meta["universe"], ctxs):
            if u.get("isDelisted"):
                continue
            out[u["name"]] = {"szDecimals": u["szDecimals"], "maxLeverage": u.get("maxLeverage", 1),
                              "dayNtlVlm": float(c.get("dayNtlVlm") or 0), "mid": float(c.get("midPx") or c.get("markPx") or 0),
                              "funding": float(c.get("funding") or 0), "oi": float(c.get("openInterest") or 0),
                              "prevDayPx": float(c.get("prevDayPx") or 0)}
        return out

    def candles_1h(self, coin: str, hours: int = 200) -> List[tuple]:
        """شموع ساعة **مقفولة** بس (آخر شمعة لسه مفتوحة بتتشال)."""
        now = int(time.time() * 1000)
        raw = self.info.candles_snapshot(coin, "1h", now - (hours + 2) * 3600_000, now)
        rows = [(x["t"] / 1000, float(x["o"]), float(x["h"]), float(x["l"]), float(x["c"]), float(x["v"])) for x in raw]
        return [r for r in rows if r[0] + 3600 <= now / 1000]

    def best_bid_ask(self, coin: str):
        book = self.info.l2_snapshot(coin)["levels"]
        return float(book[0][0]["px"]), float(book[1][0]["px"])


class LiveTrader:
    """تنفيذ حقيقي. كل الأوامر Limit «Alo» (post-only → Maker) إلا الخروج الاضطراري."""

    dry_run = False

    def __init__(self, market: Market, address: str, private_key: str, base_url: str = constants.MAINNET_API_URL):
        import eth_account
        from hyperliquid.exchange import Exchange

        self.m = market
        self.address = address
        self.ex = Exchange(eth_account.Account.from_key(private_key), base_url, account_address=address)

    # --- حالة الحساب ---
    def account_value(self) -> float:
        return account_equity(self.m.info, self.address)

    def positions(self) -> Dict[str, dict]:
        """{coin: {szi (موجب لونج/سالب شورت), entryPx}}"""
        st = self.m.info.user_state(self.address)
        return {p["position"]["coin"]: {"szi": float(p["position"]["szi"]), "entryPx": float(p["position"]["entryPx"] or 0)}
                for p in st["assetPositions"] if float(p["position"]["szi"]) != 0}

    def open_orders(self) -> List[dict]:
        return self.m.info.open_orders(self.address)

    # --- أوامر ---
    def set_leverage(self, coin: str, lev: int):
        # Cross زي القائد: رصيدك كله بيسند المراكز (في Isolated بـ 20× صفقة الـ BTC كانت تتصفّى بحركة 5%)
        return self.ex.update_leverage(lev, coin, is_cross=True)

    def limit(self, coin: str, is_buy: bool, sz: float, px: float, reduce_only: bool = False, post_only: bool = True):
        tif = "Alo" if post_only else "Ioc"
        r = self.ex.order(coin, is_buy, sz, px, {"limit": {"tif": tif}}, reduce_only=reduce_only)
        return _oid(r)

    def stop(self, coin: str, is_buy: bool, sz: float, trigger_px: float):
        """وقف على المنصة نفسها (Stop Market، reduce-only) — بيشتغل حتى لو البوت وقف."""
        r = self.ex.order(coin, is_buy, sz, trigger_px, {"trigger": {"triggerPx": trigger_px, "isMarket": True, "tpsl": "sl"}},
                          reduce_only=True)
        return _oid(r)

    def cancel(self, coin: str, oid: int):
        return self.ex.cancel(coin, oid)


def _oid(resp) -> Optional[int]:
    """رقم الأمر من رد المنصة (resting أو filled)، أو None لو اترفض."""
    try:
        st = resp["response"]["data"]["statuses"][0]
    except (KeyError, IndexError, TypeError):
        return None
    if "resting" in st:
        return st["resting"]["oid"]
    if "filled" in st:
        return st["filled"]["oid"]
    return None


def order_error(resp) -> Optional[str]:
    try:
        st = resp["response"]["data"]["statuses"][0]
        return st.get("error")
    except (KeyError, IndexError, TypeError):
        return str(resp)


def account_equity(info, address: str) -> float:
    """رصيد الحساب. حساب Unified / Portfolio Margin: كل الضمان (والربح/الخسارة) في USDC الـ Spot،
    ورصيد الـ Perps مش معبّر — ما نجمعهمش عشان ما نحسبش نفس الفلوس مرتين."""
    try:
        mode = info.post("/info", {"type": "userAbstraction", "user": address})
    except Exception:  # noqa: BLE001
        mode = None
    if mode in ("unifiedAccount", "portfolioMargin"):
        spot = info.spot_user_state(address)
        return sum(float(b["total"]) for b in spot.get("balances", []) if b["coin"] in ("USDC",))
    return float(info.user_state(address)["marginSummary"]["accountValue"])


class AccountReader:
    """قراءة رصيد ومراكز حساب بالعنوان بس (من غير مفتاح) — لزرار الحالة."""

    def __init__(self, market: Market, address: str):
        self.m, self.address = market, address

    account_value = LiveTrader.account_value
    positions = LiveTrader.positions
    open_orders = LiveTrader.open_orders


def make_reader(market: Market):
    addr = os.environ.get("HL_ACCOUNT_ADDRESS")
    return AccountReader(market, addr) if addr else None


def make_trader(market: Market):
    addr, key = os.environ.get("HL_ACCOUNT_ADDRESS"), os.environ.get("HL_API_PRIVATE_KEY")
    if addr and key:
        return LiveTrader(market, addr, key)
    return None
