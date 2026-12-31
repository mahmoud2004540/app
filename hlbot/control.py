"""
أوامر التحكم من تيليجرام (وقف / تشغيل / اقفل الكل) — ملف منفصل بيترفع على المستودع،
لأن خدمة تيليجرام والمراقب بيشتغلوا على جهازين مختلفين على GitHub.
"""

import json
import os
import subprocess
import time

PATH = os.path.join("journal", "hl_control.json")


def load(path: str = PATH) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
            return {"killed": bool(d.get("killed")), "flatten": bool(d.get("flatten"))}
    except (OSError, json.JSONDecodeError):
        return {"killed": False, "flatten": False}


def save(ctl: dict, path: str = PATH) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(ctl, f)
    push(path, "chore(control): update bot controls [skip ci]")


def push(path: str, message: str) -> None:
    """على GitHub Actions: ارفع الملف على الفرع (مع إعادة المحاولة لو المراقب رفع حاجة في نفس الوقت)."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    try:
        subprocess.run(["git", "config", "user.name", "trading-bot"], check=False)
        subprocess.run(["git", "config", "user.email", "bot@users.noreply.github.com"], check=False)
        subprocess.run(["git", "add", path], check=False)
        if subprocess.run(["git", "diff", "--cached", "--quiet", path]).returncode == 0:
            return
        subprocess.run(["git", "commit", "-m", message], check=False)
        branch = os.environ.get("GITHUB_REF_NAME") or "main"
        for _ in range(3):
            subprocess.run(["git", "pull", "--rebase", "--autostash", "origin", branch], check=False)
            if subprocess.run(["git", "push", "origin", f"HEAD:{branch}"]).returncode == 0:
                return
            time.sleep(2)
    except Exception as exc:  # noqa: BLE001
        print("control push failed", exc)
