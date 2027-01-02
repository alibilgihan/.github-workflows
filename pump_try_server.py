import os, time, json, hmac, hashlib, threading, urllib.request, urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
CHAT_ID = os.environ.get("CHAT_ID", "")
TR_KEY = os.environ.get("BINANCE_TR_API_KEY", "")
TR_SEC = os.environ.get("BINANCE_TR_SECRET_KEY", "")

AUTO_TRADE = os.environ.get("AUTO_TRADE", "false").lower() == "true"
TF = os.environ.get("TIMEFRAME", "5m")
MIN_VOL = float(os.environ.get("MIN_VOL_M", "0.5"))
MIN_SCORE = int(os.environ.get("MIN_SCORE", "45"))
MIN_MULT = float(os.environ.get("MIN_MULT", "1.3"))
COOL_MIN = int(os.environ.get("COOLDOWN_MIN", "15"))

KASA_ORANI, MAX_ISLEM = 0.10, 4
P = "https://"
FAPI = P + "fapi." + "binance.com"
SAPI = P + "api." + "binance.com"
TRAPI = P + "www." + "binance.tr/open/v1"
TAPI = P + "api." + "telegram.org/bot" + BOT_TOKEN

sent, try_set, tr_step, positions = {}, set(), {}, {}
stat = {"durum": "Baslatiliyor", "auto_trade": AUTO_TRADE, "kur": 0, "acik_islem": 0}
last_upd_id = 0

def req_json(u, body=None, headers=None, method=None):
    try:
        hdr = {"User-Agent": "Mozilla/5.0"}
        if headers: hdr.update(headers)
        data = body.encode() if isinstance(body, str) else (json.dumps(body).encode() if body else None)
        if body and not isinstance(body, str) and "Content-Type" not in hdr: hdr["Content-Type"] = "application/json"
        r = urllib.request.Request(u, data=data, headers=hdr, method=method)
        with urllib.request.urlopen(r, timeout=12) as res: return json.loads(res.read().decode())
    except Exception as e:
        print("Hata:", u, e)
        return None

def tr_signed(path, params=None, method="GET"):
    if not TR_KEY or not TR_SEC: return None
    p = dict(params or {})
    p.update({"timestamp": int(time.time() * 1000), "recvWindow": 5000})
    qs = urllib.parse.urlencode(p)
    sig = hmac.new(TR_SEC.encode(), qs.encode(), hashlib.sha256).hexdigest()
    hdr = {"X-MBX-APIKEY": TR_KEY, "Content-Type": "application/x-www-form-urlencoded"}
    return req_json(f"{TRAPI}{path}?{qs}&signature={sig}", headers=hdr, method="GET") if method == "GET" else req_json(f"{TRAPI}{path}", body=f"{qs}&signature={sig}", headers=hdr, method="POST")

def fmt(v): return f"{v:.2f}" if v >= 1000 else (f"{v:.4f}" if v >= 1 else f"{v:.6f}")

def round_step(qty, step):
    if step <= 0: return round(qty, 4)
    s = f"{step:.10f}".rstrip("0")
    dec = len(s.split(".")[1]) if "." in s else 0
    return round(int(qty / step) * step, dec)

def send_tg(txt, copy_txt=None):
    if not BOT_TOKEN or not CHAT_ID: return False
    p = {"chat_id": CHAT_ID, "text": f"<code>{txt}</code>", "parse_mode": "HTML"}
    if copy_txt: p["reply_markup"] = {"inline_keyboard": [[{"text": "Kopyala", "copy_text": {"text": copy_txt}}]]}
    r = req_json(TAPI + "/sendMessage", p)
    return bool(r and r.get("ok"))

def load_markets():
    d = req_json(SAPI + "/api/v3/exchangeInfo")
    if d and "symbols" in d:
        for s in d["symbols"]:
            if s.get("quoteAsset") == "TRY" and s.get("status") == "TRADING":
                b = s["baseAsset"]
                try_set.add(b)
                for f in s.get("filters", []):
                    if f.get("filterType") == "LOT_SIZE": tr_step[b] = float(f.get("stepSize", 0.0001))

def get_rate():
    d = req_json(SAPI + "/api/v3/ticker/price?symbol=USDTTRY")
    return float(d["price"]) if d and "price" in d else 0.0

def get_try_price(base):
    d = req_json(f"{SAPI}/api/v3/ticker/price?symbol={base}TRY")
    return float(d["price"]) if d and "price" in d else 0.0

def get_bal(asset):
    res = tr_signed("/account/spot/asset", {"asset": asset}, "GET")
    return float(res["data"].get("free", 0.0)) if res and res.get("code") == 0 and "data" in res else 0.0

def tr_buy(base, try_amt, price_try):
    qty = round_step(try_amt / price_try, tr_step.get(base, 0.0001))
    if qty <= 0: return {"code": -1, "msg": "Miktar dusuk"}, 0
    return tr_signed("/orders", {"symbol": f"{base}_TRY", "side": 0, "type": 2, "quantity": f"{qty:g}"}, "POST"), qty

def tr_sell(base, target_qty):
    real = get_bal(base)
    q = round_step(min(target_qty, real) if real > 0 else target_qty, tr_step.get(base, 0.0001))
    if q <= 0: return {"code": -1, "msg": f"Yetersiz coin: {real}"}
    return tr_signed("/orders", {"symbol": f"{base}_TRY", "side": 1, "type": 2, "quantity": f"{q:g}"}, "POST")

def check_commands():
    global last_upd_id
    if not BOT_TOKEN: return
    res = req_json(f"{TAPI}/getUpdates?offset={last_upd_id + 1}&timeout=1")
    if not res or not res.get("ok"): return
    for u in res.get("result", []):
        last_upd_id = u["update_id"]
        msg = u.get("message", {})
        if str(msg.get("chat", {}).get("id", "")) != str(CHAT_ID): continue
        txt = msg.get("text", "").strip().lower()
        if txt == "/durum":
            bal = get_bal("TRY") if TR_KEY else 0.0
            lines = [f"DURUM: {'CANLI' if AUTO_TRADE else 'SIMULASYON'}", f"Serbest TRY: {bal:.2f} TRY", f"Acik Islem: {len(positions)}/{MAX_ISLEM}"]
            for b, p in positions.items():
                cur = get_try_price(b)
                pnl = ((cur - p["entry"]) / p["entry"] * 100) if cur > 0 else 0
                lines.append(f"\n{b}TRY ({pnl:+.2f}%)\nAdet: {p['qty']:g} | Giris: {fmt(p['entry'])}\nAnlik: {fmt(cur)} | Stop: {fmt(p['sl'])}\nTP1: {fmt(p['tp1'])} | TP2: {fmt(p['tp2'])}")
            send_tg("\n".join(lines))
        elif txt == "/kapat":
            if not positions:
                send_tg("Acik islem bulunmuyor.")
            else:
                for b in list(positions.keys()):
                    if AUTO_TRADE: tr_sell(b, positions[b]["qty"])
                    del positions[b]
                send_tg("Tum acik islemler piyasa fiyatindan kapatildi.")

def manage_positions():
    for base in list(positions.keys()):
        pos = positions[base]
        cur = get_try_price(base)
        if cur <= 0: continue
        if cur <= pos["sl"]:
            if AUTO_TRADE:
                res = tr_sell(base, pos["qty"])
                if not res or res.get("code") != 0:
                    send_tg(f"STOP SATIS HATASI ({base}TRY): {res}")
                    continue
            send_tg(f"STOP LOSS SATILDI: {base}TRY\nCikis: {fmt(cur)} | Giris: {fmt(pos['entry'])}")
            del positions[base]
            continue
        if not pos["tp1_hit"] and cur >= pos["tp1"]:
            if (pos["qty"] * 0.5) * cur < 10.5:
                if AUTO_TRADE:
                    res = tr_sell(base, pos["qty"])
                    if not res or res.get("code") != 0:
                        send_tg(f"TP1 SATIS HATASI ({base}TRY): {res}")
                        continue
                send_tg(f"TP1 TAMAMI SATILDI (10 TL Limiti): {base}TRY\nCikis: {fmt(cur)}")
                del positions[base]
                continue
            sq = round_step(pos["qty"] * 0.5, tr_step.get(base, 0.0001))
            if sq > 0:
                if AUTO_TRADE:
                    res = tr_sell(base, sq)
                    if not res or res.get("code") != 0:
                        send_tg(f"TP1 KISMI HATASI ({base}TRY): {res}")
                        continue
                pos["qty"] = get_bal(base) if AUTO_TRADE else round_step(pos["qty"] - sq, tr_step.get(base, 0.0001))
                pos["sl"] = pos["entry"]
                pos["tp1_hit"] = True
                send_tg(f"TP1 ALINDI (%50 Satildi): {base}TRY\nFiyat: {fmt(cur)}\nYeni Stop: {fmt(pos['sl'])}")
                continue
        if cur >= pos["tp2"]:
            if AUTO_TRADE:
                res = tr_sell(base, pos["qty"])
                if not res or res.get("code") != 0:
                    send_tg(f"TP2 SATIS HATASI ({base}TRY): {res}")
                    continue
            send_tg(f"TP2 TAMAMLANDI (%100 Kapandi): {base}TRY\nCikis: {fmt(cur)} | Giris: {fmt(pos['entry'])}")
            del positions[base]

def ema(c, p):
    k = 2.0 / (p + 1)
    e = sum(c[:p]) / p
    for x in c[p:]: e = x * k + e * (1 - k)
    return e

def atr(kl):
    trs = [max(float(kl[i][2]) - float(kl[i][3]), abs(float(kl[i][2]) - float(kl[i-1][4])), abs(float(kl[i][3]) - float(kl[i-1][4]))) for i in range(1, len(kl))]
    return sum(trs[-14:]) / 14.0

def scan():
    if not try_set: load_markets()
    manage_positions()
    rate = get_rate()
    if not rate: return
    tks = req_json(FAPI + "/fapi/v1/ticker/24hr")
    if not tks: return
    ls = sorted([t for t in tks if t["symbol"].endswith("USDT") and float(t["quoteVolume"]) >= MIN_VOL * 1e6], key=lambda x: float(x["quoteVolume"]), reverse=True)[:300]
    sigs = []
    for c in ls:
        b = c["symbol"].replace("USDT", "")
        if try_set and b not in try_set: continue
        kl = req_json(f"{FAPI}/fapi/v1/klines?symbol={c['symbol']}&interval={TF}&limit=50")
        if not kl or len(kl) < 50: continue
        cl, vl = [float(k[4]) for k in kl], [float(k[5]) for k in kl]
        p = cl[-1]
        vm = vl[-1] / (sum(vl[-24:]) / 24.0 or 1.0)
        mom = ((p - cl[-11]) / cl[-11]) * 100.0
        chg = ((p - float(kl[-1][1])) / float(kl[-1][1])) * 100.0
        sc = (30 if ema(cl, 20) > ema(cl, 50) and p > ema(cl, 20) else 0) + (25 if vm > 1.5 else 0) + (25 if mom > 1.5 else 0) + (20 if chg > 0.3 else 0)
        if sc >= MIN_SCORE and vm >= MIN_MULT:
            a, et = atr(kl), p * rate
            sigs.append({"sc": sc, "base": b, "entry": et, "b1": fmt(et * 0.999), "b2": fmt(et * 1.001), "tp1": (p + a * 2.0) * rate, "tp2": (p + a * 3.5) * rate, "tp3": (p + a * 5.0) * rate, "sl": (p - a * 1.5) * rate})
        time.sleep(0.05)

    sigs.sort(key=lambda x: x["sc"], reverse=True)
    stat.update({"durum": "Aktif", "auto_trade": AUTO_TRADE, "kur": round(rate, 2), "acik_islem": len(positions)})

    now = time.time()
    for s in sigs:
        b = s["base"]
        if b in sent and now - sent[b] < COOL_MIN * 60: continue
            raw_msg = f"{b}TRY\nbuy {s['b1']} - {s['b2']}\nsell {fmt(s['tp1'])}, {fmt(s['tp2'])}, {fmt(s['tp3'])}\nstop {fmt(s['sl'])}"
if send_tg(raw_msg, raw_msg): sent[b] = now
if b not in positions and len(positions) < MAX_ISLEM:
if AUTO_TRADE:
free_try = get_bal("TRY")
order_try = max(free_try * KASA_ORANI, 11.5)
if free_try >= order_try:
res, qty = tr_buy(b, order_try, s["entry"])
if res and res.get("code") == 0:
real_qty = get_bal(b) or qty
positions[b] = {"entry": s["entry"], "qty": real_qty, "tp1": s["tp1"], "tp2": s["tp2"], "sl": s["sl"], "tp1_hit": False}
send_tg(f"OTOMATIK ALIM YAPILDI: {b}TRY\nAdet: {real_qty:g} | Tutar: ~{order_try:.2f} TRY\nGiris: {fmt(s['entry'])}\nTP1: {fmt(s['tp1'])}\nTP2: {fmt(s['tp2'])}\nStop: {fmt(s['sl'])}")
else:
send_tg(f"ALIM HATASI ({b}TRY): {res}")
else:
send_tg(f"YETERSIZ BAKIYE ({b}TRY): {free_try:.2f} TRY")
else:
positions[b] = {"entry": s["entry"], "qty": 1.0, "tp1": s["tp1"], "tp2": s["tp2"], "sl": s["sl"], "tp1_hit": False}
send_tg(f"[SIMULASYON] ALIM: {b}TRY\nGiris: {fmt(s['entry'])} | TP1: {fmt(s['tp1'])} | TP2: {fmt(s['tp2'])} | Stop: {fmt(s['sl'])}")
def cmd_loop():
while True:
try: check_commands()
except Exception: pass
time.sleep(3)
def loop():
load_markets()
bakiye = get_bal("TRY") if TR_KEY else 0.0
send_tg(f"Binance TR Bot Aktif.\nMod: {'CANLI ISLEM' if AUTO_TRADE else 'SIMULASYON'}\nTRY Bakiye: {bakiye:.2f} TRY\nKomutlar: /durum | /kapat")
while True:
try: scan()
except Exception as e: print("Dongu hatasi:", e)
time.sleep(20)
class H(BaseHTTPRequestHandler):
def do_GET(self):
self.send_response(200)
self.send_header("Content-type", "application/json")
self.end_headers()
self.wfile.write(json.dumps(stat).encode())
def log_message(self, *a): pass
if name == "main":
threading.Thread(target=cmd_loop, daemon=True).start()
threading.Thread(target=loop, daemon=True).start()
HTTPServer(("0.0.0.0", int(os.environ.get("PORT", "10000"))), H).serve_forever()
