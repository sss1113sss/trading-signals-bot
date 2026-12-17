import os
import requests

API = "https://api.telegram.org/bot{token}/{method}"
DISCLAIMER = ("⚠️ Не финансовый совет. Это автоматический сигнал по истории цен, "
              "он может оказаться убыточным. Решение и риск — ваши.")


def dry():
    """Without a token the bot only prints what it would send (used for test runs)."""
    return not os.getenv("TELEGRAM_BOT_TOKEN")


def _call(method, **params):
    if dry():
        if method == "sendMessage":
            print("---- would send ----\n" + params["text"])
            return {}
        return []
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    r = requests.post(API.format(token=token, method=method), json=params, timeout=30)
    r.raise_for_status()
    return r.json()["result"]


def send(chat_id, text, disclaimer=True):
    if disclaimer:
        text = f"{text}\n\n{DISCLAIMER}"
    return _call("sendMessage", chat_id=chat_id, text=text, disable_web_page_preview=True)


def updates(offset):
    return _call("getUpdates", offset=offset, timeout=0, allowed_updates=["message"])
