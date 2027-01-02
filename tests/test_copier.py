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
    def __init__(self, leader_eq, leader_pos):
        self.leader_eq, self.leader_pos = leader_eq, leader_pos

    def user_state(self, addr):
        return {"marginSummary": {"accountValue": str(self.leader_eq)},
                "assetPositions": [{"position": {"coin": c, "szi": str(s)}} for c, s in self.leader_pos.items()]}


class FakeMarket:
    def __init__(self, leader_eq, leader_pos, mids):
        self.info = FakeInfo(leader_eq, leader_pos)
        self.mids = mids

    def universe(self):
        return {c: {"szDecimals": 4, "maxLeverage": 40, "dayNtlVlm": 1e9, "mid": m} for c, m in self.mids.items()}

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

    def set_leverage(self, coin, lev):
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

        def user_state(self, a):
            return {"marginSummary": {"accountValue": "0.0"}}

    assert account_equity(I("unifiedAccount"), "0x") == 13.5
    assert account_equity(I("portfolioMargin"), "0x") == 13.5
    assert account_equity(I("default"), "0x") == 0.0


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
