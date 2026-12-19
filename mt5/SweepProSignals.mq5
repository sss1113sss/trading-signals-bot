//+------------------------------------------------------------------+
//| SweepProSignals.mq5                                              |
//| One improved version of the user's indicators (Shoh Ake Bank,    |
//| DTC, XAD ZigZag, Smart Liquidity Zones): a sweep of a CONFIRMED  |
//| swing (liquidity grab), then a confirmation candle, trend filter,|
//| London/NY hours, stop beyond the swept extreme.                  |
//| Nothing repaints: a swing is used only after its right-hand bars |
//| closed, signals are taken on CLOSED bars only.                   |
//| It NEVER trades: there is no trading call in this file.          |
//| Same rules as indicator_research.py (reports/INDICATORS*.md).    |
//+------------------------------------------------------------------+
#property copyright "trading-signals-bot"
#property version   "1.00"
#property description "Сигналы Sweep Pro в Telegram: снятие ликвидности за свингом + подтверждение + тренд. Сам НЕ торгует."
#property description "При запуске проверяет правило на истории вашего брокера и присылает реальные цифры."

input string          InpToken    = "";          // Токен Telegram-бота (можно тот же, что у GoldSignalsEA)
input string          InpChatId   = "";          // Ваш chat id (число)
input ENUM_TIMEFRAMES InpTF       = PERIOD_M15;  // Таймфрейм сигналов
input int             InpMode     = 0;           // Подтверждение: 0 = сильная свеча (Sweep Pro), 1 = слом структуры BOS
input int             InpSwing    = 5;           // Свинг: баров слева и справа (5 или 10)
input int             InpTrend    = 1;           // Тренд: 0 = нет, 1 = EMA 50 и цена по одну сторону EMA 200
input double          InpRR       = 2.0;         // Тейк в стопах (R:R 1:2 = 2.0)
input int             InpWindow   = 3;           // Сильная свеча не позже стольких баров после снятия
input int             InpBosBars  = 10;          // BOS не позже стольких баров после снятия
input double          InpMinRisk  = 2.7;         // Минимальный стоп в цене (золото: 2.7 $), меньше — спред съедает
input double          InpMaxRiskA = 3.0;         // Максимальный стоп в ATR
input int             InpHourFrom = 7;           // Часы UTC: с (07 = Лондон)
input int             InpHourTo   = 20;          // Часы UTC: до (20 = конец Нью-Йорка)
input double          InpCost     = 0.40;        // Издержки на сделку для проверки на истории (спред + проскальзывание)
input double          InpMaxSpr   = 0.15;        // Не присылать, если спред больше этой доли стопа
input bool            InpNews     = true;        // Учитывать важные новости по USD из календаря MT5
input int             InpNewsMin  = 30;          // Не присылать сигналы за столько минут до и после важной новости
input int             InpHistBars = 30000;       // Свечей для проверки на истории у брокера
input bool            InpArrows   = true;        // Рисовать сигналы на графике
input bool            InpAlert    = true;        // Ещё и окно Alert со звуком в MT5

// --- one signal ---
struct Sig
  {
   datetime t;      // open time of the signal bar (closed)
   int      dir;    // 1 buy, -1 sell
   double   entry;  // close of the signal bar
   double   sl;
   double   tp;
   double   swept;  // the swing level that was swept
  };

// --- open signals followed live ---
Sig      g_open[];
datetime g_lastBar = 0;
datetime g_lastSent = 0;
string   g_stat = "";       // history line for messages
long     g_utcShift = 0;    // server time - UTC, seconds

//+------------------------------------------------------------------+
int OnInit()
  {
   if(InpSwing < 2 || InpRR <= 0)
      return(INIT_PARAMETERS_INCORRECT);
   g_utcShift = (long)(TimeTradeServer() - TimeGMT());
   g_utcShift = (long)MathRound(g_utcShift / 900.0) * 900;
   EventSetTimer(5);
   g_stat = HistoryCheck();
   Send("✅ Sweep Pro запущен: " + _Symbol + " " + TfName(InpTF) + ".\n" + RuleText() + "\n\n" + g_stat +
        "\n\nСигналы приходят после закрытия свечи. Советник сам не торгует.");
   MqlRates r[];
   if(CopyRates(_Symbol, InpTF, 1, 1, r) == 1)
      g_lastBar = r[0].time;
   return(INIT_SUCCEEDED);
  }

void OnDeinit(const int reason) { EventKillTimer(); }

void OnTick() { Follow(); }

void OnTimer()
  {
   g_utcShift = (long)MathRound((double)(TimeTradeServer() - TimeGMT()) / 900.0) * 900;
   MqlRates r[];
   if(CopyRates(_Symbol, InpTF, 1, 1, r) != 1)
      return;
   if(r[0].time != g_lastBar)
     {
      g_lastBar = r[0].time;
      OnNewBar();
     }
   Follow();
  }

//+------------------------------------------------------------------+
//| Indicators (same math as indicator_research.py)                  |
//+------------------------------------------------------------------+
void Ema(const MqlRates &r[], int n, int len, double &out[])
  {
   ArrayResize(out, n);
   double a = 2.0 / (len + 1.0);
   out[0] = r[0].close;
   for(int i = 1; i < n; i++)
      out[i] = a * r[i].close + (1 - a) * out[i - 1];
  }

void Atr(const MqlRates &r[], int n, int len, double &out[])
  {
   ArrayResize(out, n);
   double a = 1.0 / len;
   out[0] = r[0].high - r[0].low;
   for(int i = 1; i < n; i++)
     {
      double pc = r[i - 1].close;
      double tr = MathMax(r[i].high - r[i].low, MathMax(MathAbs(r[i].high - pc), MathAbs(r[i].low - pc)));
      out[i] = a * tr + (1 - a) * out[i - 1];
     }
  }

// pivot known at bar i for the swing at bar i-L: strictly above the L bars before, not below the L bars after
bool PivotHigh(const MqlRates &r[], int i, int L)
  {
   int c = i - L;
   if(c - L < 0)
      return(false);
   for(int k = c - L; k <= i; k++)
     {
      if(k < c && r[k].high >= r[c].high) return(false);
      if(k > c && r[k].high > r[c].high) return(false);
     }
   return(true);
  }

bool PivotLow(const MqlRates &r[], int i, int L)
  {
   int c = i - L;
   if(c - L < 0)
      return(false);
   for(int k = c - L; k <= i; k++)
     {
      if(k < c && r[k].low <= r[c].low) return(false);
      if(k > c && r[k].low < r[c].low) return(false);
     }
   return(true);
  }

int UtcHour(datetime serverTime) { MqlDateTime d; TimeToStruct((datetime)(serverTime - g_utcShift), d); return(d.hour); }

//+------------------------------------------------------------------+
//| The rule. r[] oldest first, closed bars only. Fills sig[].       |
//+------------------------------------------------------------------+
int Scan(const MqlRates &r[], int n, Sig &sig[])
  {
   ArrayResize(sig, 0);
   if(n < 260)
      return(0);
   double e50[], e200[], a[];
   Ema(r, n, 50, e50);
   Ema(r, n, 200, e200);
   Atr(r, n, 14, a);
   double lsh = 0, lsl = 0;
   bool usedH = true, usedL = true, bosH = true, bosL = true;
   int swH = -1000000, swL = -1000000;
   double extH = 0, extL = 0;
   int L = InpSwing;
   int win = InpMode == 0 ? InpWindow : InpBosBars;
   for(int i = 201; i < n; i++)
     {
      if(PivotHigh(r, i, L)) { lsh = r[i - L].high; usedH = false; bosH = false; }
      if(PivotLow(r, i, L))  { lsl = r[i - L].low;  usedL = false; bosL = false; }
      bool swpL = !usedL && r[i].low < lsl && r[i].close > lsl;
      bool swpH = !usedH && r[i].high > lsh && r[i].close < lsh;
      if(swpL) { usedL = true; swL = i; extL = r[i].low; }
      if(swpH) { usedH = true; swH = i; extH = r[i].high; }
      if(i - swL <= win) extL = MathMin(extL, r[i].low);
      if(i - swH <= win) extH = MathMax(extH, r[i].high);
      bool bullBos = !bosH && r[i].close > lsh;
      bool bearBos = !bosL && r[i].close < lsl;
      if(bullBos) bosH = true;
      if(bearBos) bosL = true;
      int hr = UtcHour(r[i].time);
      if(hr < InpHourFrom || hr >= InpHourTo)
         continue;
      bool up = true, dn = true;
      if(InpTrend == 1)
        {
         up = r[i].close > e200[i] && e50[i] > e200[i];
         dn = r[i].close < e200[i] && e50[i] < e200[i];
        }
      bool buy, sell;
      if(InpMode == 0)
        {
         double body = MathAbs(r[i].close - r[i].open), avg = 0;
         for(int k = i - 9; k <= i; k++)
            avg += MathAbs(r[k].close - r[k].open);
         avg /= 10.0;
         bool bull = r[i].close > r[i].open && body > avg && r[i].close > r[i - 1].high;
         bool bear = r[i].close < r[i].open && body > avg && r[i].close < r[i - 1].low;
         buy = up && bull && i - swL <= win;
         sell = dn && bear && i - swH <= win;
        }
      else
        {
         buy = up && bullBos && i - swL <= win;
         sell = dn && bearBos && i - swH <= win;
        }
      double maxRisk = (InpMode == 0 ? InpMaxRiskA : InpMaxRiskA + 1.0) * a[i];
      if(buy)
        {
         double sl = extL - 0.1 * a[i], d = r[i].close - sl;
         if(d >= InpMinRisk && d <= maxRisk)
           {
            int k = ArraySize(sig); ArrayResize(sig, k + 1);
            sig[k].t = r[i].time; sig[k].dir = 1; sig[k].entry = r[i].close; sig[k].sl = sl;
            sig[k].tp = r[i].close + InpRR * d; sig[k].swept = lsl;
            swL = -1000000;
           }
        }
      else if(sell)
        {
         double sl = extH + 0.1 * a[i], d = sl - r[i].close;
         if(d >= InpMinRisk && d <= maxRisk)
           {
            int k = ArraySize(sig); ArrayResize(sig, k + 1);
            sig[k].t = r[i].time; sig[k].dir = -1; sig[k].entry = r[i].close; sig[k].sl = sl;
            sig[k].tp = r[i].close - InpRR * d; sig[k].swept = lsh;
            swH = -1000000;
           }
        }
     }
   return(ArraySize(sig));
  }

//+------------------------------------------------------------------+
//| History check on the broker's own bars                           |
//+------------------------------------------------------------------+
string HistoryCheck()
  {
   MqlRates r[];
   ArraySetAsSeries(r, false);
   int n = CopyRates(_Symbol, InpTF, 1, InpHistBars, r);
   if(n < 500)
      return("📈 Проверка на истории: мало свечей (" + IntegerToString(n) + "). Откройте график " + TfName(InpTF) + " и прокрутите историю назад.");
   Sig s[];
   int m = Scan(r, n, s);
   int wins = 0, losses = 0, notDone = 0;
   double gw = 0, gl = 0;
   int j = 0;
   for(int k = 0; k < m; k++)
     {
      while(j < n && r[j].time <= s[k].t) j++;
      double px = 0; bool done = false;
      for(int q = j; q < n && q < j + 300; q++)
        {
         bool hitSl = s[k].dir == 1 ? r[q].low <= s[k].sl : r[q].high >= s[k].sl;
         bool hitTp = s[k].dir == 1 ? r[q].high >= s[k].tp : r[q].low <= s[k].tp;
         if(hitSl) { px = s[k].dir == 1 ? MathMin(r[q].open, s[k].sl) : MathMax(r[q].open, s[k].sl); done = true; break; }
         if(hitTp) { px = s[k].dir == 1 ? MathMax(r[q].open, s[k].tp) : MathMin(r[q].open, s[k].tp); done = true; break; }
         if(q == j + 299) { px = r[q].close; done = true; }
        }
      if(!done) { notDone++; continue; }
      double net = s[k].dir * (px - s[k].entry) - InpCost;
      if(net > 0) { wins++; gw += net; } else { losses++; gl -= net; }
     }
   int closed = wins + losses;
   string from = n > 0 ? TimeToString(r[0].time, TIME_DATE) : "";
   if(closed == 0)
      return("📈 Проверка на истории брокера с " + from + ": сигналов не было.");
   string pf = gl > 0 ? DoubleToString(gw / gl, 2) : "—";
   return("📈 Проверка на истории вашего брокера с " + from + " (" + TfName(InpTF) + ", издержки " + DoubleToString(InpCost, 2) +
          " на сделку): " + IntegerToString(closed) + " сигналов, винрейт " + DoubleToString(100.0 * wins / closed, 0) +
          "%, PF " + pf + ", итог " + DoubleToString(gw - gl, 1) + " на 1 унцию. PF выше 1 значит прибыль.");
  }

//+------------------------------------------------------------------+
//| New closed bar: is there a signal on it?                         |
//+------------------------------------------------------------------+
void OnNewBar()
  {
   MqlRates r[];
   ArraySetAsSeries(r, false);
   int n = CopyRates(_Symbol, InpTF, 1, 1500, r);
   if(n < 300)
      return;
   Sig s[];
   int m = Scan(r, n, s);
   if(m == 0 || s[m - 1].t != r[n - 1].time || s[m - 1].t <= g_lastSent)
      return;
   Sig x = s[m - 1];
   g_lastSent = x.t;
   double risk = MathAbs(x.entry - x.sl);
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID), ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   double spr = ask - bid;
   string newsTxt; int mins; bool block;
   NewsInfo(newsTxt, mins, block);
   if(block)
     {
      Print("Sweep Pro: сигнал пропущен из-за новости. ", newsTxt);
      return;
     }
   if(spr > InpMaxSpr * risk)
     {
      Print("Sweep Pro: сигнал пропущен, спред ", DoubleToString(spr, _Digits), " больше ", DoubleToString(InpMaxSpr * 100, 0), "% стопа");
      return;
     }
   int k = ArraySize(g_open); ArrayResize(g_open, k + 1); g_open[k] = x;
   if(InpArrows)
      Draw(x);
   string head = x.dir == 1 ? "🟢 BUY " : "🔴 SELL ";
   string why = x.dir == 1
                ? "цена сняла минимум " + P(x.swept) + " и закрылась выше"
                : "цена сняла максимум " + P(x.swept) + " и закрылась ниже";
   why += InpMode == 0 ? ", затем сильная свеча в обратную сторону" : ", затем слом структуры (BOS)";
   if(InpTrend == 1)
      why += x.dir == 1 ? "; тренд вверх (EMA 50 и цена выше EMA 200)" : "; тренд вниз (EMA 50 и цена ниже EMA 200)";
   string txt = head + _Symbol + " " + TfName(InpTF) + " · Sweep Pro\n\n"
                "Вход: " + P(x.entry) + " (сейчас Bid " + P(bid) + " / Ask " + P(ask) + ")\n"
                "Стоп: " + P(x.sl) + " (" + DoubleToString(risk, 2) + ")\n"
                "Тейк: " + P(x.tp) + " (" + DoubleToString(risk * InpRR, 2) + ", R:R 1:" + DoubleToString(InpRR, 1) + ")\n"
                "Спред: " + DoubleToString(spr, _Digits) + "\n\n"
                "Почему: " + why + ".\n\n" + g_stat +
                (newsTxt != "" ? "\n\n📰 " + newsTxt : "") +
                "\n\n⚠️ Не финансовый совет. Правило на истории могло быть убыточным. Решение и риск — ваши.";
   Send(txt);
   if(InpAlert)
      Alert("Sweep Pro ", x.dir == 1 ? "BUY " : "SELL ", _Symbol, " ", P(x.entry), " SL ", P(x.sl), " TP ", P(x.tp));
  }

//+------------------------------------------------------------------+
//| Follow open signals until stop or target                         |
//+------------------------------------------------------------------+
void Follow()
  {
   int n = ArraySize(g_open);
   if(n == 0)
      return;
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   for(int k = n - 1; k >= 0; k--)
     {
      Sig x = g_open[k];
      bool hitTp = x.dir == 1 ? bid >= x.tp : bid <= x.tp;
      bool hitSl = x.dir == 1 ? bid <= x.sl : bid >= x.sl;
      if(!hitTp && !hitSl)
         continue;
      string side = x.dir == 1 ? "BUY" : "SELL";
      if(hitTp)
         Send("✅ Тейк: " + side + " " + _Symbol + " от " + P(x.entry) + " дошёл до " + P(x.tp) + " (+" + DoubleToString(MathAbs(x.tp - x.entry), 2) + ").");
      else
         Send("❌ Стоп: " + side + " " + _Symbol + " от " + P(x.entry) + " закрыт на " + P(x.sl) + " (−" + DoubleToString(MathAbs(x.entry - x.sl), 2) + ").");
      for(int q = k; q < ArraySize(g_open) - 1; q++)
         g_open[q] = g_open[q + 1];
      ArrayResize(g_open, ArraySize(g_open) - 1);
     }
  }

//+------------------------------------------------------------------+
//| Helpers                                                          |
//+------------------------------------------------------------------+
string P(double v) { return(DoubleToString(v, _Digits)); }

string TfName(ENUM_TIMEFRAMES tf)
  {
   string s = EnumToString(tf);
   StringReplace(s, "PERIOD_", "");
   return(s);
  }

string RuleText()
  {
   string t = "Правило: снятие свинга (" + IntegerToString(InpSwing) + " баров с каждой стороны) и возврат цены, ";
   t += InpMode == 0 ? "затем сильная свеча в обратную сторону не позже " + IntegerToString(InpWindow) + " баров"
                     : "затем слом структуры (BOS) не позже " + IntegerToString(InpBosBars) + " баров";
   t += InpTrend == 1 ? ", только по тренду EMA 50/200" : ", без фильтра тренда";
   t += ". Стоп за снятым экстремумом, тейк 1:" + DoubleToString(InpRR, 1) + ", часы " + IntegerToString(InpHourFrom) + "–" +
        IntegerToString(InpHourTo) + " UTC.";
   return(t);
  }

void Draw(const Sig &x)
  {
   string nm = "SweepPro_" + IntegerToString((long)x.t);
   ObjectCreate(0, nm, OBJ_ARROW, 0, x.t, x.sl);
   ObjectSetInteger(0, nm, OBJPROP_ARROWCODE, x.dir == 1 ? 233 : 234);
   ObjectSetInteger(0, nm, OBJPROP_COLOR, x.dir == 1 ? clrLime : clrRed);
   ObjectSetInteger(0, nm, OBJPROP_WIDTH, 2);
   ObjectSetString(0, nm, OBJPROP_TOOLTIP, (x.dir == 1 ? "BUY " : "SELL ") + P(x.entry) + " SL " + P(x.sl) + " TP " + P(x.tp));
   ChartRedraw();
  }

void NewsInfo(string &txt, int &mins, bool &block)
  {
   txt = ""; mins = 99999; block = false;
   if(!InpNews)
      return;
   MqlCalendarValue v[];
   datetime now = TimeTradeServer();
   if(!CalendarValueHistory(v, now - 3 * 3600, now + 12 * 3600, NULL, "USD"))
      return;
   int best = 0, bestAbs = 99999;
   string name = "";
   for(int k = 0; k < ArraySize(v); k++)
     {
      MqlCalendarEvent ev;
      if(!CalendarEventById(v[k].event_id, ev) || ev.importance != CALENDAR_IMPORTANCE_HIGH)
         continue;
      int m = (int)((v[k].time - now) / 60);
      if(m < -InpNewsMin)
         continue;
      if(MathAbs(m) < bestAbs) { bestAbs = MathAbs(m); best = m; name = ev.name; }
     }
   if(name == "")
      return;
   mins = best;
   block = MathAbs(best) <= InpNewsMin;
   if(best >= 0)
      txt = "Важная новость USD «" + name + "» через " + (best >= 60 ? IntegerToString(best / 60) + " ч " : "") + IntegerToString(best % 60) + " мин";
   else
      txt = "Важная новость USD «" + name + "» вышла " + IntegerToString(-best) + " мин назад";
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

bool Send(string text)
  {
   if(InpToken == "" || InpChatId == "")
     {
      Print(text);
      return(false);
     }
   string body = "chat_id=" + InpChatId + "&disable_web_page_preview=true&text=" + UrlEncode(text);
   char data[];
   uchar tmp[];
   int n = StringToCharArray(body, tmp, 0, WHOLE_ARRAY, CP_UTF8) - 1;
   ArrayResize(data, n);
   for(int i = 0; i < n; i++)
      data[i] = (char)tmp[i];
   char res[];
   string rh;
   ResetLastError();
   int code = WebRequest("POST", "https://api.telegram.org/bot" + InpToken + "/sendMessage",
                         "Content-Type: application/x-www-form-urlencoded\r\n", 10000, data, res, rh);
   if(code == -1)
      Print("Telegram недоступен, ошибка ", GetLastError(),
            ". Добавьте https://api.telegram.org в Сервис → Настройки → Советники → Разрешить WebRequest.");
   else if(code != 200)
      Print("Telegram ответил кодом ", code, ". Проверьте токен и chat id.");
   return(code == 200);
  }
//+------------------------------------------------------------------+
