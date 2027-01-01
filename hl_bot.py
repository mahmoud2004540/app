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
    args = ap.parse_args(argv)
    market = Market()
    trader = make_trader(market)
    st = copier.load_state()
    st.update(control.load())                  # وقف / اقفل الكل من تيليجرام
    if args.status:
        print(copier.status_text(market, trader, st))
        return 0
    msgs = copier.step(market, trader, st)
    copier.save_state(st)
    try:
        from hlbot import journal
        journal.write_markdown()              # journal/TRADING_LOG.md — سجل طريقة تداول القادة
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
