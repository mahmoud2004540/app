"""اختبارات بوت النسخ — بسوق ومنصة وهميين (من غير شبكة ولا فلوس)."""
import json

import pytest

from hlbot import copier
from hlbot import config as C


@pytest.fixture(autouse=True)
def one_leader(monkeypatch, tmp_path):
    monkeypatch.setattr(C, "LEADERS", [("0xlead", 1.0)])
    from hlbot import journal
    monkeypatch.setattr(journal, "PATH", str(tmp_path / "leader_trades.jsonl"))   # ما نكتبش في السجل الحقيقي


class FakeInfo:
    """القائد: رصيد ومراكز في السوق الأساسي، واختياري سوق HIP-3 (xyz) بضمانه لوحده (وضع default)."""

    def __init__(self, leader_eq, leader_pos, xyz_eq=0.0, xyz_pos=None):
        self.leader_eq, self.leader_pos = leader_eq, leader_pos
        self.xyz_eq, self.xyz_pos = xyz_eq, xyz_pos or {}

    def user_state(self, addr, dex=""):
        eq, pos = (self.xyz_eq, self.xyz_pos) if dex == "xyz" else (self.leader_eq, self.leader_pos) if dex == "" else (0, {})
        return {"marginSummary": {"accountValue": str(eq)},
                "assetPositions": [{"position": {"coin": c, "szi": str(s)}} for c, s in pos.items()]}

    def post(self, path, body):
        if body["type"] == "userAbstraction":
            return "default"
        raise AssertionError(body)


class FakeMarket:
    def __init__(self, leader_eq, leader_pos, mids, **xyz):
        self.info = FakeInfo(leader_eq, leader_pos, **xyz)
        self.mids = mids

    def dex_names(self):
        return ["", "xyz", "flx"]

    def universe(self, dexes=None):
        return {c: {"szDecimals": 4, "maxLeverage": 40, "dayNtlVlm": 1e9, "mid": m, "dex": "xyz" if ":" in c else ""}
                for c, m in self.mids.items()}

    def best_bid_ask(self, coin):
        m = self.mids[coin]
        return m * 0.9999, m * 1.0001


class FakeTrader:
    """أوامر Limit بتتنفّذ فورًا بالكامل (أبسط حالة)، وبنسجّل كل أمر."""

    def __init__(self, equity, pos=None):
        self.equity, self.pos, self.orders, self.log, self.lev = equity, dict(pos or {}), {}, [], {}
        self.next = 1

    def account_value(self):
        return self.equity

    def positions(self):
        return {c: {"szi": s, "entryPx": 1.0} for c, s in self.pos.items() if s}

    def open_orders(self):
        return [{"oid": o, "coin": c} for o, c in self.orders.items()]

    def set_leverage(self, coin, lev, only_isolated=False):
        self.lev[coin] = lev

    def limit(self, coin, is_buy, sz, px, reduce_only=False, post_only=True):
        self.log.append((coin, "BUY" if is_buy else "SELL", sz, reduce_only, post_only))
        self.pos[coin] = round(self.pos.get(coin, 0) + (sz if is_buy else -sz), 8)
        oid = self.next; self.next += 1
        return oid

    def cancel(self, coin, oid):
        self.orders.pop(oid, None)


def _st(tmp_path):
    return copier.load_state(str(tmp_path / "s.json"))


def test_targets_scale_to_my_capital():
    # القائد: 1,000,000$ وشورت 100 BTC (عند 50,000 = 5M$ = 500% من رأس ماله)
    tg = copier.targets([("0xlead", 1.0, 1_000_000, {"BTC": -100, "DOGE": 1000})], 100, {"BTC": 50_000, "DOGE": 0.1})
    assert abs(tg["BTC"] - (-0.01)) < 1e-12          # 0.01 BTC = 500$ = 500% من 100$
    assert tg["DOGE"] == 0.0                          # 0.1 DOGE = 0.01$ < 10$ → يتجاهل


def test_opens_same_side_with_maker_orders(tmp_path):
    m = FakeMarket(1_000_000, {"BTC": -100, "ETH": 500}, {"BTC": 50_000, "ETH": 2_000})
    t = FakeTrader(100)
    st = _st(tmp_path)
    copier.step(m, t, st, now=1000)
    sides = {c: (s, sz, post) for c, s, sz, ro, post in t.log}
    assert sides["BTC"][0] == "SELL" and abs(sides["BTC"][1] - 0.01) < 1e-9 and sides["BTC"][2] is True
    assert sides["ETH"][0] == "BUY" and abs(sides["ETH"][1] - 0.05) < 1e-9   # 500 ETH = 100% من رأس ماله
    assert t.lev["BTC"] == C.MAX_LEVERAGE


def test_follows_reduce_and_close(tmp_path):
    m = FakeMarket(1_000_000, {"BTC": -100}, {"BTC": 50_000})
    t = FakeTrader(100)
    st = _st(tmp_path)
    copier.step(m, t, st, now=1000)
    m.info.leader_pos = {"BTC": -50}                 # القائد قفّل نص الشورت
    copier.step(m, t, st, now=2000)
    assert abs(t.pos["BTC"] - (-0.005)) < 1e-9 and t.log[-1][3] is True   # reduce-only
    m.info.leader_pos = {}                           # القائد قفّل الكل
    copier.step(m, t, st, now=3000)
    assert t.pos["BTC"] == 0
    msgs = copier.step(m, t, st, now=4000)          # الرسالة بتطلع بعد ما نقرا المراكز من المنصة
    assert any("اتقفل" in x for x in msgs)


def test_flip_closes_first_then_opens(tmp_path):
    m = FakeMarket(1_000_000, {"BTC": -100}, {"BTC": 50_000})
    t = FakeTrader(100)
    st = _st(tmp_path)
    copier.step(m, t, st, now=1000)
    m.info.leader_pos = {"BTC": 100}                 # القائد قلب لونج
    copier.step(m, t, st, now=2000)
    assert t.pos["BTC"] == 0                          # الدورة الأولى: قفل
    copier.step(m, t, st, now=3000)
    assert abs(t.pos["BTC"] - 0.01) < 1e-9            # الدورة التانية: لونج


def test_killed_blocks_new_but_follows_exits(tmp_path):
    m = FakeMarket(1_000_000, {"BTC": -100}, {"BTC": 50_000})
    t = FakeTrader(100)
    st = _st(tmp_path)
    copier.step(m, t, st, now=1000)
    st["killed"] = True
    m.info.leader_pos = {"BTC": -200, "ETH": 500}    # زوّد وفتح جديد
    copier.step(m, t, st, now=2000)
    assert abs(t.pos["BTC"] - (-0.01)) < 1e-9 and "ETH" not in t.pos
    m.info.leader_pos = {}
    copier.step(m, t, st, now=3000)
    assert t.pos["BTC"] == 0                          # الخروج بيتبع حتى وهو موقوف


def test_flatten_closes_everything(tmp_path):
    m = FakeMarket(1_000_000, {"BTC": -100, "ETH": 500}, {"BTC": 50_000, "ETH": 2_000})
    t = FakeTrader(100)
    st = _st(tmp_path)
    copier.step(m, t, st, now=1000)
    st["flatten"] = True
    copier.step(m, t, st, now=2000)
    assert t.pos["BTC"] == 0 and t.pos["ETH"] == 0


def test_compounding_grows_with_equity(tmp_path):
    m = FakeMarket(1_000_000, {"BTC": -100}, {"BTC": 50_000})
    t = FakeTrader(100)
    st = _st(tmp_path)
    copier.step(m, t, st, now=1000)
    t.equity = 200                                   # الحساب كسب واتضاعف
    copier.step(m, t, st, now=2000)
    assert abs(t.pos["BTC"] - (-0.02)) < 1e-9         # المركز اتضاعف بنفس النسبة


def test_cancels_unknown_resting_orders(tmp_path):
    m = FakeMarket(1_000_000, {}, {"BTC": 50_000})
    t = FakeTrader(100)
    t.orders = {99: "BTC"}                           # أمر قديم من قبل إعادة التشغيل
    copier.step(m, t, _st(tmp_path), now=1000)
    assert t.orders == {}


def test_empty_env_settings_use_defaults(monkeypatch):
    """على GitHub المتغيّر اللي مش متحدّد بيوصل فاضي — لازم يرجع للقيمة الافتراضية مش يوقع."""
    import importlib
    monkeypatch.setenv("HL_COPY_SCALE", "")
    monkeypatch.setenv("HL_LEADER", "")
    cfg = importlib.reload(C)
    assert cfg.COPY_SCALE == 1.0 and cfg.LEADER.startswith("0x7fda")
    monkeypatch.setenv("HL_COPY_SCALE", "0.5")
    assert importlib.reload(C).COPY_SCALE == 0.5
    monkeypatch.delenv("HL_COPY_SCALE")
    importlib.reload(C)


def test_account_equity_unified_uses_spot_usdc():
    from hlbot.exchange import account_equity

    class I:
        def __init__(self, mode):
            self.mode = mode

        def post(self, path, body):
            return self.mode

        def spot_user_state(self, a):
            return {"balances": [{"coin": "USDC", "total": "13.5"}, {"coin": "HYPE", "total": "2"}]}

        def user_state(self, a, dex=""):
            return {"marginSummary": {"accountValue": "0.0" if dex == "" else "7.0"}}

    assert account_equity(I("unifiedAccount"), "0x") == 13.5
    assert account_equity(I("portfolioMargin"), "0x") == 13.5
    assert account_equity(I("default"), "0x") == 0.0
    assert account_equity(I("default"), "0x", ["", "xyz"]) == 7.0          # العادي: رصيد كل سوق بيتجمع
    assert account_equity(I("unifiedAccount"), "0x", ["", "xyz"]) == 13.5  # الموحّد: الـ Spot بس (من غير تكرار)


def test_two_leaders_split_capital_and_net():
    books = [("a", 0.5, 1_000_000, {"BTC": -100, "HYPE": 1000}),   # شورت BTC 500%، لونج HYPE (40$ → 4%)
             ("b", 0.5, 2_000_000, {"HYPE": 30_000, "ETH": 10})]   # لونج HYPE 60%، ETH صغير
    tg = copier.targets(books, 100, {"BTC": 50_000, "HYPE": 40, "ETH": 2_000})
    assert abs(tg["BTC"] - (-0.005)) < 1e-12              # نص رأس المال × 500% = 250$
    assert abs(tg["HYPE"] - (0.05 + 0.75)) < 1e-9         # 2$ + 30$ = 32$ → بيتجمعوا قبل حد الـ 10$
    assert tg["ETH"] == 0.0                               # 0.5$ أقل من 10$


def test_leaders_env_parsing(monkeypatch):
    import importlib
    monkeypatch.setenv("HL_LEADERS", "0xAAA:3, 0xbbb:1")
    cfg = importlib.reload(C)
    assert cfg.LEADERS == [("0xaaa", 0.75), ("0xbbb", 0.25)]
    monkeypatch.delenv("HL_LEADERS")
    cfg = importlib.reload(C)
    assert len(cfg.LEADERS) == 2 and abs(sum(w for _, w in cfg.LEADERS) - 1) < 1e-12


def test_journal_records_leader_moves_with_market_context(tmp_path):
    from hlbot import journal

    class M:
        def candles_1h(self, coin, hours):
            return [(i * 3600, 100 + i * 0.1, 101 + i * 0.1, 99 + i * 0.1, 100 + i * 0.1, 1000) for i in range(200)]

    uni = {"BTC": {"mid": 120.0, "funding": 0.0000125, "oi": 1000, "dayNtlVlm": 5e6},
           "ETH": {"mid": 2000.0}}
    st, p = {}, str(tmp_path / "j.jsonl")
    book = lambda pos, det=None: [("0xl", 1.0, 1_000_000, pos, det or {})]
    assert journal.record(M(), book({"BTC": -100}), uni, st, 1000, p) == 0          # أول لقطة
    assert journal.record(M(), book({"BTC": -100.5}), uni, st, 1060, p) == 0        # تعديل صغير = ضوضاء
    n = journal.record(M(), book({"BTC": -150, "ETH": 1}, {"BTC": {"entryPx": 110, "upnl": -500}}), uni, st, 1120, p)
    assert n == 2
    rows = [json.loads(x) for x in open(p)]
    btc = next(r for r in rows if r["coin"] == "BTC")
    assert btc["action"] == "add" and btc["side"] == "short" and btc["in_profit"] is False
    assert btc["rsi1h"] == 100.0 and btc["rsi4h"] == 100.0 and btc["ch24h"] is not None and btc["funding_8h_pct"] == 0.01
    assert journal.record(M(), book({"ETH": 1}), uni, st, 1180, p) == 1              # قفل BTC
    assert json.loads(open(p).readlines()[-1])["action"] == "close"
    assert "حركة" in journal.report(p)


def test_trading_log_markdown(tmp_path):
    from hlbot import journal
    base = {"leader": "0x7fdafde5cfb5465924316eced2d3715494c517d1", "coin": "ZEC", "px": 1000, "ch24h": 5.0, "ch7d": 30.0,
            "rsi1h": 60, "rsi4h": 75, "range_pos_7d": 90, "vol24h_vs_avg": 2.0, "size_before_pct": -4, "size_after_pct": -5}
    rows = [dict(base, ts=1.8e9 + i, time="2027-01-01 10:00", action="add", side="short", in_profit=False) for i in range(4)]
    p, md = tmp_path / "j.jsonl", tmp_path / "log.md"
    p.write_text("".join(json.dumps(r) + "\n" for r in rows))
    journal.write_markdown(str(p), str(md))
    text = md.read_text()
    assert "BobbyBigSize" in text and "زوّد شورت" in text and "تشبّع شراء" in text and "بيعزّز عكس الحركة" in text
    assert "آخر 40 حركة" in text


def test_telegram_log_button(monkeypatch, tmp_path):
    import telegram_commands as tc
    from hlbot import journal
    assert tc._norm("📒 سجل التداول") == "/log"
    assert "لسه مفيش" in tc._handle("📒 سجل التداول")
    row = {"leader": "0x7fdafde5cfb5465924316eced2d3715494c517d1", "coin": "ETH", "action": "reduce", "side": "long",
           "ts": 1.8e9, "time": "2027-01-01 10:00", "ch24h": 2, "ch7d": 5, "rsi4h": 66, "range_pos_7d": 84, "in_profit": True}
    open(journal.PATH, "w").write("".join(json.dumps(row) + "\n" for _ in range(6)))
    out = tc._handle("سجل التداول")
    assert "قفل / تقليل لونج" in out and "TRADING_LOG.md" in out


def test_move_reasons_are_consistent():
    from hlbot import journal
    base = {"ch4h": 0.2, "rsi4h": 75, "range_pos_24h": 85}
    assert "باع بعد طلوع" in journal.reason(dict(base, action="add", side="short", ch1h=1.5, in_profit=False))
    assert "بيعزّز وهو خسران" in journal.reason(dict(base, action="add", side="short", ch1h=1.5, in_profit=False))
    r = journal.reason(dict(base, action="reduce", side="long", ch1h=3.0, in_profit=False))
    assert "قلّل المخاطرة" in r and "خد ربح" not in r
    assert journal.reason(dict(base, action="reduce", side="short", ch1h=-2.0, in_profit=True)).startswith("خد ربح بعد ما السعر نزل")
    assert journal.cases_of({"action": "flip", "side": "long"}) == ["open_long", "close_short"]


# ───────── السجل الدقيق (fills) ─────────

def _fill(t, tid, coin="ZEC", side="B", sz="1", px="100", start="0", d="Open Long", pnl="0", crossed=False):
    return {"coin": coin, "px": px, "sz": sz, "side": side, "time": t, "startPosition": start, "dir": d,
            "closedPnl": pnl, "hash": "h", "oid": tid, "crossed": crossed, "fee": "-0.01", "tid": tid}


class FillInfo:
    def __init__(self, fills, page=3):
        self.fills, self.page, self.calls = fills, page, 0

    def post(self, path, body):
        self.calls += 1
        if body["type"] == "userFillsByTime":
            got = [f for f in self.fills if body["startTime"] <= f["time"] <= body["endTime"]]
            return got[: self.page]
        if body["type"] == "candleSnapshot":
            r = body["req"]
            return [{"t": t, "o": "1", "h": "2", "l": "0.5", "c": "1.5", "v": "10"}
                    for t in range(r["startTime"] // 60000 * 60000, r["endTime"], 60000)]


def test_fills_aggregate_per_minute_exact():
    from hlbot import fills_log
    rows = fills_log.aggregate("0xl", [_fill(60_000, 1, sz="1", px="100", start="0"),
                                       _fill(60_500, 2, sz="3", px="104", start="1", crossed=True),
                                       _fill(125_000, 3, side="A", sz="2", px="110", start="4", d="Close Long", pnl="20")])
    a, b = rows
    assert a["n"] == 2 and a["sz"] == 4 and a["vwap"] == 103 and a["px_min"] == 100 and a["px_max"] == 104
    assert a["t0"] == 60_000 and a["t1"] == 60_500 and a["maker"] == 0.5 and a["pos_start"] == 0 and a["pos_end"] == 4
    assert b["dir"] == "Close Long" and b["pnl"] == 20 and b["pos_end"] == 2 and b["minute"] == "1970-01-01T00:02"


def test_fills_poll_pages_dedupes_and_advances_cursor(tmp_path, monkeypatch):
    from hlbot import fills_log
    monkeypatch.setattr(fills_log, "PAGE", 3)                     # صفحات صغيرة عشان نختبر التقليب
    fills = [_fill(1_000_000 + i * 10_000, i) for i in range(10)] + [_fill(1_000_000 + 9 * 10_000, 99)]  # نفس الملي ثانية
    info, st = FillInfo(fills, page=3), {"fills_cursor": {"0xl": 1_000_000}}
    fills_log.poll(info, ["0xl"], st, 1_200_000, base=str(tmp_path))
    rows = [json.loads(x) for x in open(tmp_path / "1970-01-01.jsonl")]
    assert sum(r["n"] for r in rows) == 11                        # كل العمليات، من غير تكرار رغم الصفحات
    assert st["fills_cursor"]["0xl"] == 1_140_000                 # لحد (الدقيقة الحالية − دقيقة)
    fills_log.poll(info, ["0xl"], st, 1_200_000, base=str(tmp_path))
    assert sum(json.loads(x)["n"] for x in open(tmp_path / "1970-01-01.jsonl")) == 11   # مفيش تكرار في الدورة الجاية


def test_candles_archive_appends_only_new_closed_bars(tmp_path):
    from hlbot import fills_log
    info = FillInfo([])
    now = 10 * 86400_000
    fills_log.archive_candles(info, ["ZEC", "xyz:GOLD"], now, base=str(tmp_path))
    lines = open(tmp_path / "ZEC.csv").read().splitlines()
    assert lines[0] == "t_ms,o,h,l,c,v" and len(lines) == 1 + 3 * 1440   # 3 أيام شموع مقفولة
    assert (tmp_path / "xyz_GOLD.csv").exists()
    fills_log.archive_candles(info, ["ZEC"], now + 5 * 60_000, base=str(tmp_path))
    lines2 = open(tmp_path / "ZEC.csv").read().splitlines()
    ts = [int(x.split(",")[0]) for x in lines2[1:]]
    assert len(lines2) == len(lines) + 5 and ts == sorted(set(ts))



def test_copies_stock_markets_with_total_capital(tmp_path):
    """القائد: 1M$ في الكريبتو + 1M$ في سوق الأسهم (xyz) = رأس مال 2M$. شورت BTC بـ 5M$ = 250% من رأس ماله كله."""
    m = FakeMarket(1_000_000, {"BTC": -100}, {"BTC": 50_000, "xyz:GOLD": 4_000},
                   xyz_eq=1_000_000, xyz_pos={"xyz:GOLD": 500})          # لونج ذهب 2M$ = 100%
    t = FakeTrader(100)
    st = _st(tmp_path)
    copier.step(m, t, st, now=1000)
    assert st["dexes"]["0xlead"] == ["", "xyz"]                           # اكتشف سوق الأسهم (flx فاضي)
    assert abs(t.pos["BTC"] - (-0.005)) < 1e-9                             # 250$ = 250% من 100$ (مش 500%)
    assert abs(t.pos["xyz:GOLD"] - 0.025) < 1e-9                           # 100$ ذهب = 100%


def test_crypto_only_setting_skips_stock_markets(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "MARKETS", "crypto")
    m = FakeMarket(1_000_000, {"BTC": -100}, {"BTC": 50_000, "xyz:GOLD": 4_000}, xyz_eq=1_000_000, xyz_pos={"xyz:GOLD": 500})
    t = FakeTrader(100)
    copier.step(m, t, _st(tmp_path), now=1000)
    assert "xyz:GOLD" not in t.pos and abs(t.pos["BTC"] - (-0.01)) < 1e-9


def test_rejected_orders_are_reported_once_per_hour(tmp_path):
    class Rejecting(FakeTrader):
        def limit(self, *a, **k):
            self.last_error = "Insufficient margin to place order."
            return None

    m = FakeMarket(1_000_000, {"BTC": -100}, {"BTC": 50_000})
    t, st = Rejecting(100), _st(tmp_path)
    assert any("رفضت" in x and "Insufficient margin" in x for x in copier.step(m, t, st, now=1000))
    assert not any("رفضت" in x for x in copier.step(m, t, st, now=1060))      # نفس الساعة: من غير تكرار
    assert any("رفضت" in x for x in copier.step(m, t, st, now=1000 + 3700))   # بعد ساعة: تذكير


def test_post_only_rejection_is_silent(tmp_path):
    class PostOnly(FakeTrader):
        def limit(self, *a, **k):
            self.last_error = "Post only order would have immediately matched, bbo was 50000@50001."
            return None

    m = FakeMarket(1_000_000, {"BTC": -100}, {"BTC": 50_000})
    assert not any("رفضت" in x for x in copier.step(m, PostOnly(100), _st(tmp_path), now=1000))


def test_plan_lists_orders_without_trading(tmp_path):
    m = FakeMarket(1_000_000, {"BTC": -100}, {"BTC": 50_000, "xyz:GOLD": 4_000}, xyz_eq=1_000_000, xyz_pos={"xyz:GOLD": 500})
    t = FakeTrader(100, {"BTC": -0.01})                                     # شورت 500$ (النسبة القديمة الغلط)
    out = copier.plan(m, t, _st(tmp_path))
    assert t.log == []                                                      # ولا أمر
    assert "BTC" in out and "شراء 250.00$" in out and "(قفل بس)" in out    # يقفّل نص الشورت
    assert "xyz:GOLD" in out and "شراء 100.00$" in out
    assert "بعد النسخ 3.50×" in out


def test_every_position_change_is_notified(tmp_path):
    m = FakeMarket(1_000_000, {"BTC": -100}, {"BTC": 50_000})
    t, st = FakeTrader(100), _st(tmp_path)
    copier.step(m, t, st, now=1000)                          # أول دورة: بيفتح
    m.info.leader_pos = {"BTC": -104}                        # القائد زوّد 4% بس
    msgs = copier.step(m, t, st, now=1060)
    msgs += copier.step(m, t, st, now=1120)
    joined = "\n".join(msgs)
    assert "📣 اتنفّذ على حسابك" in joined and "BTC" in joined
    m.info.leader_pos = {}
    joined = "\n".join(copier.step(m, t, st, now=1180) + copier.step(m, t, st, now=1240))
    assert "✅ BTC: اتقفل المركز" in joined


def test_price_moves_alone_send_nothing(tmp_path):
    m = FakeMarket(1_000_000, {"BTC": -100}, {"BTC": 50_000})
    t, st = FakeTrader(100), _st(tmp_path)
    copier.step(m, t, st, now=1000)
    copier.step(m, t, st, now=1060)
    m.mids["BTC"] = 51_000                                   # السعر اتحرك، الكمية زي ما هي
    assert not any("📣" in x for x in copier.step(m, t, st, now=1120))


def test_balance_jump_is_notified(tmp_path):
    m = FakeMarket(1_000_000, {"BTC": -100}, {"BTC": 50_000})
    t, st = FakeTrader(100), _st(tmp_path)
    copier.step(m, t, st, now=1000)
    t.equity = 150
    assert any("رصيدك اتغيّر فجأة" in x and "إيداع" in x for x in copier.step(m, t, st, now=1060))
