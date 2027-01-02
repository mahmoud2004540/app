#!/usr/bin/env python3
"""
تشغيل دورة واحدة من بوت النسخ على Hyperliquid وإرسال اللي حصل على تيليجرام.

  python hl_bot.py              # المراقب على GitHub بيشغّله كل دقيقة
  python hl_bot.py --status     # يطبع حالة البوت

حقيقي لما HL_ACCOUNT_ADDRESS و HL_API_PRIVATE_KEY موجودين، وإلا قراءة بس.
"""

import argparse
import os
import sys
import time

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from hlbot import control, copier
from hlbot.exchange import Market, make_trader


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--plan", action="store_true", help="اطبع الأوامر اللي هتتعمل من غير تنفيذ")
    args = ap.parse_args(argv)
    market = Market()
    st = copier.load_state()
    st.update(control.load())                  # وقف / اقفل الكل من تيليجرام
    # كل الأسواق اللي القادة أو حسابك شغالين فيها (كريبتو + أسهم وسلع) — بتتعرف كل ساعة
    dex_map = copier.active_dexes(market, st, time.time(), os.environ.get("HL_ACCOUNT_ADDRESS"))
    trader = make_trader(market, copier.all_dexes(dex_map))
    if args.plan:
        from hlbot.exchange import make_reader
        reader = make_reader(market, copier.all_dexes(dex_map))
        print(copier.plan(market, reader, st) if reader else "مفيش HL_ACCOUNT_ADDRESS")
        return 0
    if args.status:
        print(copier.status_text(market, trader, st))
        return 0
    msgs = copier.step(market, trader, st)
    copier.save_state(st)
    try:
        import time as _t
        from hlbot import journal
        if _t.time() - st.get("md_ts", 0) >= 600:   # journal/TRADING_LOG.md كل 10 دقايق (البيانات كبيرة)
            journal.write_markdown()
            st["md_ts"] = _t.time()
            copier.save_state(st)
    except Exception as exc:  # noqa: BLE001
        print("log", exc)
    for m in msgs:
        print(m)
    token, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if msgs and token and chat:
        import telegram_commands as tc
        tc.send_text(token, chat, "\n\n".join(msgs))
    return 0


if __name__ == "__main__":
    sys.exit(main())
