#!/usr/bin/env python3
"""أوامر تيليجرام: حالة بوت النسخ، وقف/تشغيل، اقفل الكل، وتنبيهات الأسعار."""
from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request

OFFSET_PATH = os.path.join("journal", "tg_offset.json")
KEYBOARD = json.dumps({
    "keyboard": [
        ["📊 حالة البوت", "🔔 تنبيهاتي"],
        ["⛔ وقف البوت", "▶️ شغّل البوت"],
        ["📒 سجل التداول", "🧯 اقفل الكل"],
    ],
    "resize_keyboard": True,
    "persistent": True,
}, ensure_ascii=False)
HELP = (
    "🤖 بوت نسخ BobbyBigSize على Hyperliquid — بيمشي وراه بنفس النسب من رأس مالك.\n"
    "📊 حالة البوت = رصيدك ومراكزك ومراكز القائد.\n"
    "⛔ وقف البوت = ما يفتحش ولا يزوّد (لكن يقفّل ورا القائد). ▶️ شغّل البوت = يرجع ينسخ.\n"
    "🧯 اقفل الكل = يقفّل كل مراكزك ويوقف البوت.\n"
    "📒 سجل التداول = المحترفين بيدخلوا ويخرجوا امتى (بيتسجّل لوحده).\n"
    "🔔 تنبيه سعر: «تنبيه BTC 100000» • «راقب BTC 500» (كل ما يتحرك 500$) • «تنبيهاتي» • «الغي الكل»."
)
CONFIRM_FLATTEN = "تأكيد اقفل الكل"


def _api(token, method, params=None):
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = urllib.parse.urlencode(params).encode("utf-8") if params else None
    req = urllib.request.Request(url, data=data)
    with urllib.request.urlopen(req, timeout=90) as resp:
        return json.loads(resp.read().decode("utf-8"))


def send_text(token, chat_id, text):
    if len(text) > 4000:
        text = text[:3990] + "\n…"
    return _api(token, "sendMessage", {"chat_id": chat_id, "text": text, "reply_markup": KEYBOARD})


def _offset():
    try:
        with open(OFFSET_PATH, encoding="utf-8") as fh:
            return int(json.load(fh).get("offset", 0))
    except Exception:
        return 0


def _save_offset(value):
    os.makedirs("journal", exist_ok=True)
    with open(OFFSET_PATH, "w", encoding="utf-8") as fh:
        json.dump({"offset": value}, fh)


def _status():
    from hlbot import control, copier
    from hlbot.exchange import Market, make_reader
    import time
    market = Market()
    st = copier.load_state()
    st.update(control.load())
    dex_map = copier.active_dexes(market, st, time.time(), os.environ.get("HL_ACCOUNT_ADDRESS"))
    return copier.status_text(market, make_reader(market, copier.all_dexes(dex_map)), st)


LOG_URL = "https://github.com/mahmoud2004540/app/blob/main/journal/TRADING_LOG.md"


def _log_summary():
    """ملخص سجل طريقة تداول القادة + رابط السجل الكامل."""
    import subprocess
    from hlbot import journal
    if os.environ.get("GITHUB_ACTIONS") == "true":   # هات آخر سجل رفعه البوت
        subprocess.run(["git", "pull", "-q", "--rebase", "--autostash", "origin", os.environ.get("GITHUB_REF_NAME") or "main"],
                       check=False)
    try:
        rows = [json.loads(x) for x in open(journal.PATH, encoding="utf-8") if x.strip()]
    except OSError:
        rows = []
    if not rows:
        return "📒 لسه مفيش حركات متسجّلة."
    lines = [f"📒 سجل طريقة تداول المحترفين — {len(rows)} حركة ({rows[0]['time']} → {rows[-1]['time']} UTC)"]
    for addr, name in journal.LEADER_NAMES.items():
        g_all = [r for r in rows if r["leader"] == addr]
        if not g_all:
            continue
        lines.append(f"\n👤 {name}:")
        for key, label in journal.CASES:
            g = [r for r in g_all if key in journal.cases_of(r)]
            if len(g) >= 5:
                lines.append(journal._case_rule(key, label, g).replace("**", "").replace("  - ", "   ▫️ "))
    lines.append(f"\nالسجل الكامل (جداول + آخر 40 حركة):\n{LOG_URL}")
    return "\n".join(lines)


def _set_control(**kw):
    from hlbot import control
    ctl = control.load()
    ctl.update(kw)
    control.save(ctl)
    return ctl


def _norm(text):
    t = (text or "").strip().lower().split("@", 1)[0]
    aliases = {
        "📊 حالة البوت": "/status", "حالة البوت": "/status", "الحالة": "/status", "حالة": "/status", "status": "/status",
        "⛔ وقف البوت": "/stop", "وقف البوت": "/stop", "stop": "/stop",
        "▶️ شغّل البوت": "/resume", "شغّل البوت": "/resume", "شغل البوت": "/resume", "resume": "/resume",
        "🧯 اقفل الكل": "/flatten",
        "📒 سجل التداول": "/log", "سجل التداول": "/log", "السجل": "/log", "سجل": "/log", "اقفل الكل": "/flatten", "flatten": "/flatten",
        "start": "/start", "help": "/help",
    }
    if t in aliases:
        return aliases[t]
    if t.startswith("/"):
        return t.split()[0]
    return t


def _handle(text):
    raw = (text or "").strip()
    from hlbot import price_alerts
    alert_reply = price_alerts.handle_text(raw)
    if alert_reply is not None:
        return alert_reply
    if raw == CONFIRM_FLATTEN:
        _set_control(killed=True, flatten=True)
        return "🧯 تمام — البوت هيقفّل كل مراكزك في خلال دقيقة أو اتنين، ووقف النسخ. ابعت «▶️ شغّل البوت» لما تحب يرجع."
    cmd = _norm(raw)
    if cmd in ("/start", "/help"):
        return HELP + "\n\n" + _status()
    if cmd == "/status":
        return _status()
    if cmd == "/log":
        return _log_summary()
    if cmd == "/stop":
        _set_control(killed=True)
        return "⛔ وقفت البوت: مش هيفتح ولا يزوّد صفقات، لكن هيفضل يقفّل ورا القائد. مراكزك المفتوحة زي ما هي."
    if cmd == "/resume":
        _set_control(killed=False, flatten=False)
        return "▶️ البوت رجع ينسخ القائد بنفس النسب من رأس مالك."
    if cmd == "/flatten":
        return f"⚠️ ده هيقفّل كل مراكزك الحقيقية بسعر السوق ويوقف البوت. لو متأكد ابعت بالظبط:\n{CONFIRM_FLATTEN}"
    if cmd.startswith("/"):
        return "أمر مش معروف.\n" + HELP
    return None


def process_inbox():
    token = os.environ.get("TELEGRAM_TOKEN")
    chat_id = str(os.environ.get("TELEGRAM_CHAT_ID") or "")
    if not token or not chat_id:
        return 0
    off = _offset()
    upd = _api(token, "getUpdates", {"timeout": "0", "limit": "50", "offset": str(off)})
    if not upd.get("ok"):
        return 1
    max_id = off
    for item in upd.get("result") or []:
        max_id = max(max_id, int(item.get("update_id") or 0) + 1)
        msg = item.get("message") or {}
        if str((msg.get("chat") or {}).get("id") or "") != chat_id:
            continue
        reply = _handle(msg.get("text") or "")
        if reply:
            send_text(token, chat_id, reply)
    if max_id != off:
        _save_offset(max_id)
    return 0


if __name__ == "__main__":
    sys.exit(process_inbox())
