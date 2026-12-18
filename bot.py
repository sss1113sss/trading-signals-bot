"""Signals bot: run once per closed candle (GitHub Actions cron).

It never places trades. It checks the strategies chosen by research.py, sends new
signals to Telegram, follows each signal until its exit and reports the result.
State lives in data/state.json; every signal is logged in data/signals_log.csv.
"""
import csv
import json
import os
import time
from datetime import datetime, timedelta, timezone

import pandas as pd

from signals import data
from signals import telegram as tg
from signals.strategies import BY_KEY

gold = None
STATE = "data/state.json"
LOG = "data/signals_log.csv"
SELECTED = "signals/selected.json"
BARS = {"1h": 600, "4h": 600, "1d": 400}


def load(path, default):
    try:
        return json.load(open(path))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def fmt(p):
    if p >= 1000:
        return f"{p:,.2f}".replace(",", " ")
    return f"{p:.4f}" if p >= 1 else f"{p:.6f}"


TF_RU = {"1h": "1 час", "4h": "4 часа", "1d": "1 день"}
TASHKENT = timezone(timedelta(hours=5))


def indicators_now(df):
    from signals import indicators as ta
    return {"rsi": float(ta.rsi(df.close, 14).iloc[-1]), "adx": float(ta.adx(df, 14).iloc[-1]),
            "atr": float(ta.atr(df, 14).iloc[-1])}


def signal_text(sym, tf, side, st, x, price, sl, tp, ind, bar_time, source):
    """One signal per message, laid out like a typical MT5 signal channel, with real numbers only."""
    tfr = TF_RU.get(tf, tf)
    rr = ""
    if sl and tp and price != sl:
        k = abs(tp - price) / abs(price - sl)
        rr = f" (R:R 1:{k:.2f}: риск {abs(price - sl):.2f} $, цель {abs(tp - price):.2f} $ на унцию)"
    L = [f"{'🟢 BUY' if side == 1 else '🔴 SELL'} SIGNAL · {tfr}"]
    if x.get("test"):
        L.append("🧪 ТЕСТ: стратегия не прошла полную проверку 2018–2023")
    L += ["", f"📊 Инструмент: {sym}", f"📐 Стратегия: {st.name}", f"⏰ Таймфрейм: {tfr}", "",
          f"💰 Вход: {fmt(price)} (закрытие свечи, Bid)",
          f"🔴 Стоп-лосс: {fmt(sl) if sl else 'нет, выход по правилу'}",
          f"🎯 Тейк-профит: {fmt(tp) if tp else 'нет, выход по правилу'}{rr}",
          f"📈 Винрейт на истории 2024–2026: {x['oos_winrate']:.0%} из {x['oos_trades']} сделок, PF {x['oos_pf']:.2f}",
          f"🚪 Выход: {st.exit_text}", ""]
    q = gold.LAST_QUOTE if gold else None
    if q and not source.startswith("yahoo"):
        L.append(f"💹 Последняя цена: Bid {fmt(q[1])} / Ask {fmt(q[2])} ({q[0].astimezone(TASHKENT):%H:%M} Ташкент)")
        L.append(f"📊 Спред у поставщика данных: {round((q[2] - q[1]) * 100)} п., у вашего брокера в MT5 он свой")
    elif source.startswith("yahoo"):
        L.append("💹 Данные: фьючерс GC=F, цена у брокера в MT5 может отличаться на несколько долларов")
    L += [f"📉 RSI: {ind['rsi']:.1f} | ADX: {ind['adx']:.1f} | ATR: {ind['atr']:.2f}", "",
          f"⏰ Время сигнала: {datetime.now(timezone.utc).astimezone(TASHKENT):%Y-%m-%d %H:%M} (Ташкент), "
          f"свеча с {bar_time.astimezone(TASHKENT):%H:%M}", "Бот сам напишет, когда сделку закрыть."]
    return "\n".join(L)


def handle_commands(state, chat_id, sel):
    """Answer /start, /status and /open sent since the last run."""
    try:
        ups = tg.updates(state.get("update_offset", 0))
    except Exception as e:
        print("getUpdates failed:", e)
        return
    print(f"new messages to the bot: {len(ups)}")
    for u in ups:
        state["update_offset"] = u["update_id"] + 1
        m = u.get("message") or {}
        cid, text = m.get("chat", {}).get("id"), (m.get("text") or "").strip().lower()
        if not cid:
            continue
        if not chat_id:
            if text.startswith("/start"):
                tg.send(cid, f"Ваш chat id: {cid}\nДобавьте его в секрет TELEGRAM_CHAT_ID в репозитории, "
                             "и бот начнёт присылать сигналы сюда.", disclaimer=False)
            continue
        if str(cid) != str(chat_id):
            continue  # the bot talks only to its owner
        if text.startswith("/start") or text.startswith("/status"):
            lines = ["Бот работает. Стратегии в работе:"] + [
                f"• {'🧪 ТЕСТ ' if s.get('test') else ''}{BY_KEY[s['strategy']].name} ({s['tf']}): "
                f"2024+ винрейт {s['oos_winrate']:.0%}, PF {s['oos_pf']:.2f}" for s in sel] if sel else [
                "Ни одна стратегия не прошла проверку, поэтому сигналов нет. Подробности в reports/RESULTS.md."]
            tg.send(cid, "\n".join(lines), disclaimer=False)
        elif text.startswith("/stats"):
            tg.send(cid, forward_stats(), disclaimer=False)
        elif text.startswith("/open"):
            op = state.get("open", [])
            tg.send(cid, "Открытых сигналов нет." if not op else "\n".join(
                f"• {o['symbol']} {o['tf']} {'BUY' if o['side'] == 1 else 'SELL'} от {fmt(o['entry'])} ({BY_KEY[o['strategy']].name})"
                for o in op), disclaimer=False)


def forward_stats():
    """Results of the signals the bot actually sent (forward test)."""
    if not os.path.exists(LOG):
        return "Закрытых сигналов пока нет."
    df = pd.read_csv(LOG)
    lines = ["Результаты отправленных сигналов (после комиссии):"]
    for (k, tf), g in df.groupby(["strategy", "tf"]):
        w, l = g.result[g.result > 0].sum(), -g.result[g.result <= 0].sum()
        pf = f"{w / l:.2f}" if l > 0 else "∞"
        lines.append(f"• {BY_KEY[k].name} ({tf}): {len(g)} сделок, винрейт {(g.result > 0).mean():.0%}, "
                     f"PF {pf}, сумма {g.result.sum() * 100:+.2f}%")
    return "\n".join(lines)


def check_exit(o, df, st, rules):
    """Walk the bars after the last check; return (price, reason) once the signal is over."""
    since = pd.Timestamp(o["checked"])
    bars = df[df.index > since]
    for t, b in bars.iterrows():
        o["bars"] += 1
        if o["side"] == 1:
            if o.get("sl") and b.low <= o["sl"]:
                return min(b.open, o["sl"]), "стоп", t
            if o.get("tp") and b.high >= o["tp"]:
                return max(b.open, o["tp"]), "тейк", t
            if rules.exit_long is not None and bool(rules.exit_long.get(t, False)):
                return b.close, "правило выхода", t
        else:
            if o.get("sl") and b.high >= o["sl"]:
                return max(b.open, o["sl"]), "стоп", t
            if o.get("tp") and b.low <= o["tp"]:
                return min(b.open, o["tp"]), "тейк", t
            if rules.exit_short is not None and bool(rules.exit_short.get(t, False)):
                return b.close, "правило выхода", t
        if st.max_bars and o["bars"] >= st.max_bars:
            return b.close, "время вышло", t
        o["checked"] = str(t)
    return None, None, None


def log_row(row):
    new = not os.path.exists(LOG)
    with open(LOG, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(row))
        if new:
            w.writeheader()
        w.writerow(row)


def main():
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if tg.dry():
        print("Нет секрета TELEGRAM_BOT_TOKEN: пробный запуск, сообщения только печатаются, состояние не сохраняется")
        chat_id = "dry-run"
        global STATE, LOG
        STATE, LOG = "/tmp/state.json", "/tmp/signals_log.csv"
    else:
        try:
            print(f"Токен принят Telegram, бот @{tg.me().get('username')}; chat id {'задан' if chat_id else 'ещё не задан'}")
        except Exception as e:
            print("Токен не работает:", e)
            raise SystemExit(1)
    cfg = load(SELECTED, {"symbols": [], "selected": []})
    sel = cfg["selected"] + ([] if os.getenv("TEST_SIGNALS", "on").lower() == "off" else cfg.get("watch", []))
    symbols = os.getenv("SYMBOLS", ",".join(cfg["symbols"] or ["XAUUSD"])).split(",")
    state = load(STATE, {"open": [], "last_bar": {}})
    handle_commands(state, chat_id, sel)
    if chat_id and not tg.dry() and state.get("welcomed") != chat_id:
        names = "\n".join(f"• {'🧪 ТЕСТ ' if x.get('test') else ''}{BY_KEY[x['strategy']].name} ({x['tf']})" for x in sel)
        tg.send(chat_id, "✅ Бот подключён. Сигналы по золоту XAUUSD будут приходить сюда, "
                         "проверка идёт раз в час по будням.\nСтратегии в работе:\n" + (names or "нет") +
                         "\nКоманды: /status, /open, /stats.")
        state["welcomed"] = chat_id
        print("welcome message sent")
    if not chat_id or not sel:
        json.dump(state, open(STATE, "w"), indent=1)
        print("no chat id yet" if not chat_id else "no strategy passed the backtest: no signals")
        return

    global gold
    from signals import gold
    gold.DEADLINE = time.time() + int(os.getenv("DOWNLOAD_BUDGET_S", "600"))
    frames = {}
    for s in symbols:
        for tf in sorted({x["tf"] for x in sel}):
            try:
                frames[(s, tf)] = data.recent(s, tf, BARS[tf])
            except Exception as e:
                print(f"data {s} {tf} failed: {e}")

    # 1) follow open signals to their exit
    still = []
    for o in state["open"]:
        df = frames.get((o["symbol"], o["tf"]))
        st = BY_KEY[o["strategy"]]
        if df is None:
            still.append(o)
            continue
        px, why, t = check_exit(o, df, st, st.build(df))
        if px is None:
            still.append(o)
            continue
        cost = float(os.getenv("COST_USD", "0.50")) / o["entry"] if data.is_fx(o["symbol"]) else 0.0024
        res = o["side"] * (px / o["entry"] - 1) - cost
        tg.send(chat_id, f"{'✅' if res > 0 else '❌'} ЗАКРЫТЬ {o['symbol']} {o['tf']} "
                         f"{'BUY' if o['side'] == 1 else 'SELL'}\nПричина: {why}\n"
                         f"Вход {fmt(o['entry'])} → выход {fmt(px)}\nРезультат с комиссией: {res * 100:+.2f}%\n"
                         f"Стратегия: {st.name}")
        log_row({"strategy": o["strategy"], "symbol": o["symbol"], "tf": o["tf"], "side": o["side"],
                 "entry_time": o["time"], "entry": o["entry"], "exit_time": str(t), "exit": px,
                 "reason": why, "result": round(res, 5)})
    state["open"] = still

    # 2) new signals on the last closed candle
    busy = {(o["strategy"], o["symbol"], o["tf"]) for o in state["open"]}
    for (s, tf), df in frames.items():
        if len(df) < 250:
            continue
        t = df.index[-1]
        key = f"{s}|{tf}"
        if state["last_bar"].get(key) == str(t):
            continue  # already evaluated this candle
        state["last_bar"][key] = str(t)
        fired = {1: [], -1: []}
        for x in (x for x in sel if x["tf"] == tf):
            st = BY_KEY[x["strategy"]]
            if (st.key, s, tf) in busy:
                continue
            if os.getenv("SHOW_LAST"):  # test run: report what the last candle says
                print(f"  {s} {tf} {st.key}: last bar {t}, close {df.close.iloc[-1]:.2f}, source {df.attrs.get('source')}")
            r = st.build(df)
            if bool(r.long.iloc[-1]) and not bool(r.short.iloc[-1]):
                fired[1].append((st, x, float(r.atr.iloc[-1])))
            elif bool(r.short.iloc[-1]) and not bool(r.long.iloc[-1]):
                fired[-1].append((st, x, float(r.atr.iloc[-1])))
        if fired[1] and fired[-1]:
            print(f"{s} {tf}: strategies disagree, no signal")
            continue
        for side, lst in fired.items():
            if not lst:
                continue
            price = float(df.close.iloc[-1])
            ind = indicators_now(df)
            for st, x, a in lst:
                r_ = st.build(df)
                sl = price - side * st.sl_atr * a if st.sl_atr else None
                tp = price + side * st.tp_atr * a if st.tp_atr else None
                if r_.sl_dist is not None:
                    sl = price - side * float(r_.sl_dist.iloc[-1])
                if r_.tp_dist is not None:
                    tp = price + side * float(r_.tp_dist.iloc[-1])
                tg.send(chat_id, signal_text(s, tf, side, st, x, price, sl, tp, ind, t, df.attrs.get("source", "")))
                state["open"].append({"strategy": st.key, "symbol": s, "tf": tf, "side": side, "entry": price,
                                      "sl": sl, "tp": tp, "time": str(t), "checked": str(t), "bars": 0})
            print("sent", s, tf, side, [st.key for st, _, _ in lst])
    json.dump(state, open(STATE, "w"), indent=1)


if __name__ == "__main__":
    main()
