//+------------------------------------------------------------------+
//| GoldSignalsEA.mq5                                                |
//| Sends gold (XAUUSD) signals to Telegram the moment a candle      |
//| closes. It NEVER trades: there is no trading call in this file.  |
//| Same rules as the GitHub bot (signals/strategies.py).            |
//+------------------------------------------------------------------+
#property copyright "trading-signals-bot"
#property version   "1.00"
#property description "Сигналы по золоту в Telegram сразу после закрытия свечи. Сам НЕ торгует: в коде нет ни одной торговой команды."
#property description "Все стратегии с пометкой ТЕСТ: ни одна не прошла полную проверку на истории 2018-2023."

input string InpToken      = "";    // Токен Telegram-бота (от @BotFather)
input string InpChatId     = "";    // Ваш chat id (число)
input bool   InpCRSI_H1    = true;  // Connors RSI, H1
input bool   InpScalp05_H4 = true;  // Откат по тренду, тейк 0.5 / стоп 3 ATR, H4
input bool   InpScalp03_H4 = true;  // Откат по тренду, тейк 0.3 / стоп 6 ATR, H4
input bool   InpSuper_H4   = true;  // Supertrend + ADX, H4
input bool   InpDonch_H4   = true;  // Пробой канала Дончиана 20/10, H4
input bool   InpIBS_D1     = true;  // IBS (сила закрытия бара), D1
input bool   InpChannel    = false; // Тренд+ADX+RSI R:R 1:2 на таймфрейме графика (на истории M1-M15 убыточно)
input bool   InpAlert      = true;  // Ещё и окно Alert со звуком в MT5
input bool   InpPush       = false; // Ещё и push в мобильный MT5
input int    InpBars       = 600;   // Сколько свечей брать для расчёта

enum Kind { K_CRSI, K_SCALP, K_SUPER, K_DONCH, K_IBS, K_CHANNEL };

struct Strat
  {
   string            name;
   int               kind;
   ENUM_TIMEFRAMES   tf;
   bool              on;
   double            sl_atr;   // 0 = no stop
   double            tp_atr;   // 0 = no target
   int               max_bars; // 0 = no time exit
   string            stats;
   string            exit_text;
   datetime          last_bar;
   // open signal
   int               side;     // 0 none, 1 buy, -1 sell
   double            entry, sl, tp;
   int               bars;
  };

Strat S[7];
int   NS = 0;

//+------------------------------------------------------------------+
void Add(string name, int kind, ENUM_TIMEFRAMES tf, bool on, double sl, double tp, int mx, string stats, string ex)
  {
   S[NS].name = name; S[NS].kind = kind; S[NS].tf = tf; S[NS].on = on;
   S[NS].sl_atr = sl; S[NS].tp_atr = tp; S[NS].max_bars = mx;
   S[NS].stats = stats; S[NS].exit_text = ex; S[NS].last_bar = 0; S[NS].side = 0;
   S[NS].entry = 0; S[NS].sl = 0; S[NS].tp = 0; S[NS].bars = 0;
   NS++;
  }

//+------------------------------------------------------------------+
int OnInit()
  {
   NS = 0;
   Add("Connors RSI", K_CRSI, PERIOD_H1, InpCRSI_H1, 0, 0, 0,
       "69% из 230 сделок, PF 1.48", "когда Connors RSI вернётся к 70 (BUY) или 30 (SELL)");
   Add("Откат по тренду, тейк 0.5 / стоп 3 ATR", K_SCALP, PERIOD_H4, InpScalp05_H4, 3.0, 0.5, 48,
       "86% из 96 сделок, PF 1.34", "тейк 0.5 ATR, стоп 3 ATR, не дольше 48 свечей");
   Add("Откат по тренду, тейк 0.3 / стоп 6 ATR", K_SCALP, PERIOD_H4, InpScalp03_H4, 6.0, 0.3, 96,
       "97% из 108 сделок, PF 2.21", "тейк 0.3 ATR, стоп 6 ATR, не дольше 96 свечей");
   Add("Supertrend + ADX (тренд)", K_SUPER, PERIOD_H4, InpSuper_H4, 3.0, 0, 0,
       "43% из 42 сделок, PF 1.65", "при развороте Supertrend, стоп 3 ATR");
   Add("Пробой канала Дончиана 20/10 (тренд)", K_DONCH, PERIOD_H4, InpDonch_H4, 2.0, 0, 0,
       "39% из 129 сделок, PF 1.40", "при пробое 10-свечного минимума (BUY) или максимума (SELL), стоп 2 ATR");
   Add("IBS (сила закрытия бара)", K_IBS, PERIOD_D1, InpIBS_D1, 0, 0, 0,
       "78% из 58 сделок, PF 1.46", "когда свеча закроется у своего максимума (BUY) или минимума (SELL)");
   Add("Тренд + ADX + RSI, R:R 1:2", K_CHANNEL, (ENUM_TIMEFRAMES)_Period, InpChannel, 1.0, 2.0, 120,
       "на M1-M15 в 2025-2026 убыточно: PF 0.72-0.85", "стоп 1 ATR, тейк 2 ATR");

   for(int k = 0; k < NS; k++)
      S[k].last_bar = iTime(_Symbol, S[k].tf, 1); // start from the next closed candle
   EventSetTimer(5);

   if(InpToken == "" || InpChatId == "")
     {
      Print("Впишите токен бота и chat id в настройках советника (вкладка Входные параметры).");
      return(INIT_SUCCEEDED);
     }
   string on = "";
   for(int k = 0; k < NS; k++)
      if(S[k].on)
         on += "\n• " + S[k].name + " (" + TfName(S[k].tf) + ")";
   Send("✅ Советник в MT5 запущен на " + _Symbol + ". Сигналы придут сразу после закрытия свечи.\n"
        "Советник не торгует, только присылает сообщения.\nСтратегии (все 🧪 ТЕСТ):" + on, false);
   return(INIT_SUCCEEDED);
  }

void OnDeinit(const int reason) { EventKillTimer(); }
void OnTick() {}

//+------------------------------------------------------------------+
void OnTimer()
  {
   for(int k = 0; k < NS; k++)
     {
      if(!S[k].on)
         continue;
      datetime t = iTime(_Symbol, S[k].tf, 1);
      if(t == 0 || t == S[k].last_bar)
         continue;
      if(S[k].last_bar == 0)
        {
         S[k].last_bar = t; // history arrived after start: wait for the next closed candle
         continue;
        }
      MqlRates r[];
      ArraySetAsSeries(r, false);
      int n = CopyRates(_Symbol, S[k].tf, 1, InpBars, r); // closed candles, oldest first
      if(n < 300)
         continue; // history still loading: try again on the next timer tick
      S[k].last_bar = t;
      Evaluate(k, r, n);
     }
  }

//+------------------------------------------------------------------+
//| Indicators, written to match signals/indicators.py               |
//+------------------------------------------------------------------+
void Ema(const double &x[], int n, int p, double &out[])
  {
   ArrayResize(out, n);
   double a = 2.0 / (p + 1);
   out[0] = x[0];
   for(int i = 1; i < n; i++)
      out[i] = a * x[i] + (1 - a) * out[i - 1];
  }

double Sma(const double &x[], int i, int p)
  {
   if(i < p - 1)
      return(EMPTY_VALUE);
   double s = 0;
   for(int j = i - p + 1; j <= i; j++)
      s += x[j];
   return(s / p);
  }

void Rsi(const double &x[], int n, int p, double &out[])
  {
   ArrayResize(out, n);
   ArrayInitialize(out, EMPTY_VALUE);
   double up = 0, dn = 0, a = 1.0 / p;
   for(int i = 1; i < n; i++)
     {
      double d = x[i] - x[i - 1];
      double u = d > 0 ? d : 0, w = d < 0 ? -d : 0;
      if(i == 1) { up = u; dn = w; }
      else { up = a * u + (1 - a) * up; dn = a * w + (1 - a) * dn; }
      if(i >= p)
         out[i] = dn == 0 ? 100.0 : 100.0 - 100.0 / (1.0 + up / dn);
     }
  }

void Atr(const MqlRates &r[], int n, int p, double &out[])
  {
   ArrayResize(out, n);
   double a = 1.0 / p;
   for(int i = 0; i < n; i++)
     {
      double tr = r[i].high - r[i].low;
      if(i > 0)
         tr = MathMax(tr, MathMax(MathAbs(r[i].high - r[i - 1].close), MathAbs(r[i].low - r[i - 1].close)));
      out[i] = i == 0 ? tr : a * tr + (1 - a) * out[i - 1];
     }
  }

void Adx(const MqlRates &r[], int n, int p, const double &atr[], double &out[])
  {
   ArrayResize(out, n);
   double a = 1.0 / p, sp = 0, sm = 0, adx = 0;
   bool started = false;
   for(int i = 0; i < n; i++)
     {
      double pdm = 0, mdm = 0;
      if(i > 0)
        {
         double up = r[i].high - r[i - 1].high, dn = r[i - 1].low - r[i].low;
         if(up > dn && up > 0) pdm = up;
         if(dn > up && dn > 0) mdm = dn;
        }
      if(i == 0) { sp = pdm; sm = mdm; }
      else { sp = a * pdm + (1 - a) * sp; sm = a * mdm + (1 - a) * sm; }
      double pdi = atr[i] > 0 ? 100 * sp / atr[i] : 0, mdi = atr[i] > 0 ? 100 * sm / atr[i] : 0;
      if(pdi + mdi > 0) // like pandas: skip bars where DX is undefined
        {
         double dx = 100 * MathAbs(pdi - mdi) / (pdi + mdi);
         adx = started ? a * dx + (1 - a) * adx : dx;
         started = true;
        }
      out[i] = adx;
     }
  }

void SuperDir(const MqlRates &r[], int n, double &dir[])
  {
   double atr[];
   Atr(r, n, 10, atr);
   ArrayResize(dir, n);
   double fu = 0, fd = 0;
   dir[0] = 1;
   for(int i = 0; i < n; i++)
     {
      double hl2 = (r[i].high + r[i].low) / 2, up = hl2 - 3 * atr[i], dn = hl2 + 3 * atr[i];
      if(i == 0) { fu = up; fd = dn; continue; }
      double pfu = fu, pfd = fd;
      fu = r[i - 1].close > pfu ? MathMax(up, pfu) : up;
      fd = r[i - 1].close < pfd ? MathMin(dn, pfd) : dn;
      if(dir[i - 1] == 1 && r[i].close < fu) dir[i] = -1;
      else if(dir[i - 1] == -1 && r[i].close > fd) dir[i] = 1;
      else dir[i] = dir[i - 1];
     }
  }

void ConnorsRsi(const double &c[], int n, double &out[])
  {
   double r3[], st[], rs[];
   Rsi(c, n, 3, r3);
   ArrayResize(st, n);
   st[0] = 0;
   for(int i = 1; i < n; i++)
     {
      if(c[i] > c[i - 1]) st[i] = st[i - 1] > 0 ? st[i - 1] + 1 : 1;
      else if(c[i] < c[i - 1]) st[i] = st[i - 1] < 0 ? st[i - 1] - 1 : -1;
      else st[i] = 0;
     }
   Rsi(st, n, 2, rs);
   ArrayResize(out, n);
   ArrayInitialize(out, EMPTY_VALUE);
   for(int i = 101; i < n; i++)
     {
      double roc = c[i] / c[i - 1] - 1;
      int cnt = 0;
      for(int j = i - 99; j < i; j++)
         if(c[j] / c[j - 1] - 1 < roc) cnt++;
      if(r3[i] != EMPTY_VALUE && rs[i] != EMPTY_VALUE)
         out[i] = (r3[i] + rs[i] + 100.0 * cnt / 99.0) / 3.0;
     }
  }

//+------------------------------------------------------------------+
//| One closed candle for strategy k: exit check first, then entry   |
//+------------------------------------------------------------------+
void Evaluate(int k, const MqlRates &r[], int n)
  {
   int i = n - 1;
   double c[];
   ArrayResize(c, n);
   for(int j = 0; j < n; j++)
      c[j] = r[j].close;
   double atr[], rsi14[], adx[], e50[], e200[];
   Atr(r, n, 14, atr);
   Rsi(c, n, 14, rsi14);
   Adx(r, n, 14, atr, adx);
   Ema(c, n, 50, e50);
   Ema(c, n, 200, e200);
   double s200 = Sma(c, i, 200);

   bool L = false, Sh = false, XL = false, XS = false;
   switch(S[k].kind)
     {
      case K_CRSI:
        {
         double cr[];
         ConnorsRsi(c, n, cr);
         if(cr[i] != EMPTY_VALUE && s200 != EMPTY_VALUE)
           {
            L = c[i] > s200 && cr[i] < 10; Sh = c[i] < s200 && cr[i] > 90;
            XL = cr[i] > 70; XS = cr[i] < 30;
           }
         break;
        }
      case K_SCALP:
         L = c[i] > e200[i] && e50[i] > e200[i] && rsi14[i] < 40;
         Sh = c[i] < e200[i] && e50[i] < e200[i] && rsi14[i] > 60;
         break;
      case K_SUPER:
        {
         double d[];
         SuperDir(r, n, d);
         bool fu = d[i] == 1 && d[i - 1] == -1, fd = d[i] == -1 && d[i - 1] == 1;
         L = fu && adx[i] > 20; Sh = fd && adx[i] > 20; XL = fd; XS = fu;
         break;
        }
      case K_DONCH:
        {
         double hi20 = r[i - 1].high, lo20 = r[i - 1].low, hi10 = r[i - 1].high, lo10 = r[i - 1].low;
         for(int j = i - 20; j < i; j++) { hi20 = MathMax(hi20, r[j].high); lo20 = MathMin(lo20, r[j].low); }
         for(int j = i - 10; j < i; j++) { hi10 = MathMax(hi10, r[j].high); lo10 = MathMin(lo10, r[j].low); }
         L = c[i] > hi20; Sh = c[i] < lo20; XL = c[i] < lo10; XS = c[i] > hi10;
         break;
        }
      case K_IBS:
        {
         double rng = r[i].high - r[i].low;
         if(rng > 0 && s200 != EMPTY_VALUE)
           {
            double v = (c[i] - r[i].low) / rng;
            L = c[i] > s200 && v < 0.15; Sh = c[i] < s200 && v > 0.85; XL = v > 0.75; XS = v < 0.25;
           }
         break;
        }
      case K_CHANNEL:
         L = e50[i] > e200[i] && adx[i] > 25 && rsi14[i] > 50 && rsi14[i - 1] <= 50;
         Sh = e50[i] < e200[i] && adx[i] > 25 && rsi14[i] < 50 && rsi14[i - 1] >= 50;
         break;
     }

   // 1) follow the open signal (same order as the backtest: stop, target, rule, time)
   if(S[k].side != 0)
     {
      S[k].bars++;
      string why = "";
      double px = c[i];
      if(S[k].side == 1)
        {
         if(S[k].sl > 0 && r[i].low <= S[k].sl) { why = "стоп-лосс"; px = S[k].sl; }
         else if(S[k].tp > 0 && r[i].high >= S[k].tp) { why = "тейк-профит"; px = S[k].tp; }
         else if(XL) why = "правило выхода";
        }
      else
        {
         if(S[k].sl > 0 && r[i].high >= S[k].sl) { why = "стоп-лосс"; px = S[k].sl; }
         else if(S[k].tp > 0 && r[i].low <= S[k].tp) { why = "тейк-профит"; px = S[k].tp; }
         else if(XS) why = "правило выхода";
        }
      if(why == "" && S[k].max_bars > 0 && S[k].bars >= S[k].max_bars)
         why = "вышло время (" + IntegerToString(S[k].max_bars) + " свечей)";
      if(why != "")
        {
         double res = S[k].side * (px - S[k].entry);
         Send((res > 0 ? "✅" : "❌") + " ЗАКРЫТЬ " + (S[k].side == 1 ? "BUY" : "SELL") + " " + _Symbol + " · " + TfName(S[k].tf) +
              "\n📐 " + S[k].name + "\nПричина: " + why + "\nВход " + P(S[k].entry) + " → выход " + P(px) +
              " (" + (res >= 0 ? "+" : "") + DoubleToString(res, 2) + " $ на унцию до спреда и комиссии)", true);
         S[k].side = 0;
        }
      return; // one signal at a time per strategy
     }

   // 2) new signal
   int side = (L && !Sh) ? 1 : ((Sh && !L) ? -1 : 0);
   if(side == 0)
      return;
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID), ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   double entry = side == 1 ? ask : bid;
   if(entry <= 0)
      entry = c[i];
   double a = atr[i];
   S[k].side = side; S[k].entry = entry; S[k].bars = 0;
   S[k].sl = S[k].sl_atr > 0 ? entry - side * S[k].sl_atr * a : 0;
   S[k].tp = S[k].tp_atr > 0 ? entry + side * S[k].tp_atr * a : 0;

   string rr = "";
   if(S[k].sl > 0 && S[k].tp > 0)
      rr = " (R:R 1:" + DoubleToString(S[k].tp_atr / S[k].sl_atr, 2) + ": риск " + DoubleToString(S[k].sl_atr * a, 2) +
           " $, цель " + DoubleToString(S[k].tp_atr * a, 2) + " $ на унцию)";
   long spread = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);
   string tf = TfName(S[k].tf);
   string m = (side == 1 ? "🟢 BUY" : "🔴 SELL") + " SIGNAL · " + tf +
              "\n🧪 ТЕСТ: стратегия не прошла полную проверку 2018–2023\n" +
              "\n📊 Инструмент: " + _Symbol + " (цена вашего брокера в MT5)" +
              "\n📐 Стратегия: " + S[k].name +
              "\n⏰ Таймфрейм: " + tf + "\n" +
              "\n💰 Вход: " + P(entry) + (side == 1 ? " (Ask)" : " (Bid)") +
              "\n🔴 Стоп-лосс: " + (S[k].sl > 0 ? P(S[k].sl) : "нет, выход по правилу") +
              "\n🎯 Тейк-профит: " + (S[k].tp > 0 ? P(S[k].tp) : "нет, выход по правилу") + rr +
              "\n📈 Винрейт на истории 2024–2026: " + S[k].stats +
              "\n🚪 Выход: " + S[k].exit_text + "\n" +
              "\n💹 Текущая цена: Bid " + P(bid) + " / Ask " + P(ask) +
              "\n📊 Спред: " + IntegerToString(spread) + " пунктов" +
              "\n📉 RSI: " + DoubleToString(rsi14[i], 1) + " | ADX: " + DoubleToString(adx[i], 1) + " | ATR: " + DoubleToString(a, 2) + "\n" +
              "\n⏰ Время сигнала: " + TimeToString(TimeGMT() + 5 * 3600, TIME_DATE | TIME_MINUTES) + " (Ташкент)" +
              "\nСоветник сам напишет, когда сделку закрыть.";
   Send(m, true);
  }

//+------------------------------------------------------------------+
string P(double x) { return(DoubleToString(x, _Digits)); }

string TfName(ENUM_TIMEFRAMES tf)
  {
   switch(tf)
     {
      case PERIOD_M1:  return("1 минута");
      case PERIOD_M5:  return("5 минут");
      case PERIOD_M15: return("15 минут");
      case PERIOD_M30: return("30 минут");
      case PERIOD_H1:  return("1 час");
      case PERIOD_H4:  return("4 часа");
      case PERIOD_D1:  return("1 день");
     }
   return(EnumToString(tf));
  }

string UrlEncode(string s)
  {
   uchar b[];
   int n = StringToCharArray(s, b, 0, WHOLE_ARRAY, CP_UTF8);
   string out = "";
   for(int i = 0; i < n; i++)
     {
      uchar ch = b[i];
      if(ch == 0)
         break;
      if((ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9') || ch == '-' || ch == '_' || ch == '.' || ch == '~')
         out += CharToString(ch);
      else
         out += StringFormat("%%%02X", ch);
     }
   return(out);
  }

bool Send(string text, bool disclaimer)
  {
   if(disclaimer)
      text += "\n\n⚠️ Не финансовый совет. Это автоматический сигнал по истории цен, он может оказаться убыточным. Решение и риск — ваши.";
   if(InpAlert && disclaimer)
      Alert(StringSubstr(text, 0, StringFind(text, "\n")));
   if(InpPush && disclaimer)
      SendNotification(StringSubstr(text, 0, 255));
   if(InpToken == "" || InpChatId == "")
     {
      Print(text);
      return(false);
     }
   string body = "chat_id=" + InpChatId + "&disable_web_page_preview=true&text=" + UrlEncode(text);
   uchar tmp[];
   int n = StringToCharArray(body, tmp, 0, WHOLE_ARRAY, CP_UTF8) - 1; // drop the closing zero
   char data[];
   ArrayResize(data, n);
   for(int i = 0; i < n; i++)
      data[i] = (char)tmp[i];
   char res[];
   string rh;
   ResetLastError();
   int code = WebRequest("POST", "https://api.telegram.org/bot" + InpToken + "/sendMessage",
                         "Content-Type: application/x-www-form-urlencoded\r\n", 10000, data, res, rh);
   if(code == -1)
     {
      Print("Telegram недоступен, ошибка ", GetLastError(),
            ". Добавьте https://api.telegram.org в Сервис → Настройки → Советники → Разрешить WebRequest.");
      return(false);
     }
   if(code != 200)
      Print("Telegram ответил кодом ", code, ". Проверьте токен и chat id.");
   return(code == 200);
  }
//+------------------------------------------------------------------+
