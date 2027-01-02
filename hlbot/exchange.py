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


ISOLATED_LEV = 3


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
    """بيانات السوق العلنية — لكل الأسواق: العقود الأساسية ("") وأسواق HIP-3 (زي xyz للأسهم والسلع)."""

    def __init__(self, base_url: str = constants.MAINNET_API_URL):
        self.info = Info(base_url, skip_ws=True)
        self._dex_names = None

    def dex_names(self) -> List[str]:
        """"" = السوق الأساسي، وبعده كل أسواق HIP-3 بالترتيب."""
        if self._dex_names is None:
            self._dex_names = [""] + [d["name"] for d in (self.info.post("/info", {"type": "perpDexs"}) or [])[1:] if d]
        return self._dex_names

    def universe(self, dexes: Optional[List[str]] = None) -> Dict[str, dict]:
        """{coin: {szDecimals, maxLeverage, dayNtlVlm, mid, dex, ...}} للعقود الشغالة في الأسواق دي."""
        out = {}
        for dex in dexes or [""]:
            meta, ctxs = self.info.post("/info", {"type": "metaAndAssetCtxs", "dex": dex})
            for u, c in zip(meta["universe"], ctxs):
                if u.get("isDelisted"):
                    continue
                out[u["name"]] = {"szDecimals": u["szDecimals"], "maxLeverage": u.get("maxLeverage", 1), "dex": dex,
                                  "onlyIsolated": bool(u.get("onlyIsolated")),
                                  "dayNtlVlm": float(c.get("dayNtlVlm") or 0), "mid": float(c.get("midPx") or c.get("markPx") or 0),
                                  "funding": float(c.get("funding") or 0), "oi": float(c.get("openInterest") or 0),
                                  "prevDayPx": float(c.get("prevDayPx") or 0)}
        return out

    def candles_1h(self, coin: str, hours: int = 200) -> List[tuple]:
        """شموع ساعة **مقفولة** بس (آخر شمعة لسه مفتوحة بتتشال). طلب مباشر عشان يشتغل مع xyz:GOLD وغيره."""
        now = int(time.time() * 1000)
        raw = self.info.post("/info", {"type": "candleSnapshot",
                                       "req": {"coin": coin, "interval": "1h", "startTime": now - (hours + 2) * 3600_000, "endTime": now}})
        rows = [(x["t"] / 1000, float(x["o"]), float(x["h"]), float(x["l"]), float(x["c"]), float(x["v"])) for x in raw]
        return [r for r in rows if r[0] + 3600 <= now / 1000]

    def best_bid_ask(self, coin: str):
        book = self.info.post("/info", {"type": "l2Book", "coin": coin})["levels"]
        return float(book[0][0]["px"]), float(book[1][0]["px"])


class LiveTrader:
    """تنفيذ حقيقي. كل الأوامر Limit «Alo» (post-only → Maker) إلا الخروج الاضطراري."""

    dry_run = False
    last_error = None

    def __init__(self, market: Market, address: str, private_key: str, base_url: str = constants.MAINNET_API_URL,
                 dexes: Optional[List[str]] = None):
        import eth_account
        from hyperliquid.exchange import Exchange

        self.m = market
        self.address = address
        self.dexes = dexes or [""]
        # perp_dexs عشان الـ SDK يعرف أرقام عقود أسواق HIP-3 (xyz:TSLA وغيرها)
        self.ex = Exchange(eth_account.Account.from_key(private_key), base_url, account_address=address,
                           perp_dexs=self.dexes)

    # --- حالة الحساب ---
    def account_value(self) -> float:
        return account_equity(self.m.info, self.address, self.dexes)

    def positions(self) -> Dict[str, dict]:
        """{coin: {szi (موجب لونج/سالب شورت), entryPx}} في كل الأسواق."""
        out = {}
        for dex in self.dexes:
            st = self.m.info.user_state(self.address, dex)
            out.update({p["position"]["coin"]: {"szi": float(p["position"]["szi"]), "entryPx": float(p["position"]["entryPx"] or 0)}
                        for p in st["assetPositions"] if float(p["position"]["szi"]) != 0})
        return out

    def open_orders(self) -> List[dict]:
        out = []
        for dex in self.dexes:
            out += self.m.info.open_orders(self.address, dex)
        return out

    # --- أوامر ---
    def set_leverage(self, coin: str, lev: int, only_isolated: bool = False):
        # Cross زي القائد: رصيدك كله بيسند المراكز (في Isolated بـ 20× صفقة الـ BTC كانت تتصفّى بحركة 5%).
        # بعض عقود HIP-3 Isolated بس → رافعة 3× بس عشان الصفقة ما تتصفّاش بحركة صغيرة (تتصفّى عند حوالي −30%).
        r = None if only_isolated else self.ex.update_leverage(lev, coin, is_cross=True)
        if only_isolated or (isinstance(r, dict) and r.get("status") != "ok"):
            r = self.ex.update_leverage(min(lev, ISOLATED_LEV), coin, is_cross=False)
        self.last_error = None if isinstance(r, dict) and r.get("status") == "ok" else f"رافعة: {r}"
        return r

    def limit(self, coin: str, is_buy: bool, sz: float, px: float, reduce_only: bool = False, post_only: bool = True):
        tif = "Alo" if post_only else "Ioc"
        r = self.ex.order(coin, is_buy, sz, px, {"limit": {"tif": tif}}, reduce_only=reduce_only)
        oid = _oid(r)
        self.last_error = None if oid else order_error(r)
        return oid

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


def account_equity(info, address: str, dexes: Optional[List[str]] = None) -> float:
    """رأس مال الحساب كله.
    Unified / Portfolio Margin: كل الضمان (والربح/الخسارة) في USDC الـ Spot — رصيد كل سوق مش معبّر،
    فما نجمعهوش عشان ما نحسبش نفس الفلوس مرتين.
    العادي (default / disabled): كل سوق ليه ضمانه لوحده → نجمع رصيد السوق الأساسي + كل سوق HIP-3."""
    try:
        mode = info.post("/info", {"type": "userAbstraction", "user": address})
    except Exception:  # noqa: BLE001
        mode = None
    if mode in ("unifiedAccount", "portfolioMargin"):
        spot = info.spot_user_state(address)
        return sum(float(b["total"]) for b in spot.get("balances", []) if b["coin"] in ("USDC",))
    return sum(float(info.user_state(address, dex)["marginSummary"]["accountValue"]) for dex in (dexes or [""]))


class AccountReader:
    """قراءة رصيد ومراكز حساب بالعنوان بس (من غير مفتاح) — لزرار الحالة."""

    def __init__(self, market: Market, address: str, dexes: Optional[List[str]] = None):
        self.m, self.address, self.dexes = market, address, dexes or [""]

    account_value = LiveTrader.account_value
    positions = LiveTrader.positions
    open_orders = LiveTrader.open_orders


def make_reader(market: Market, dexes: Optional[List[str]] = None):
    addr = os.environ.get("HL_ACCOUNT_ADDRESS")
    return AccountReader(market, addr, dexes) if addr else None


def make_trader(market: Market, dexes: Optional[List[str]] = None):
    addr, key = os.environ.get("HL_ACCOUNT_ADDRESS"), os.environ.get("HL_API_PRIVATE_KEY")
    if addr and key:
        return LiveTrader(market, addr, key, dexes=dexes)
    return None
