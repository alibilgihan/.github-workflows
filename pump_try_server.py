import os, time, json, hmac, hashlib, threading, urllib.request, urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
TR_KEY = os.environ.get("BINANCE_TR_API_KEY", "").strip()
TR_SEC = os.environ.get("BINANCE_TR_SECRET_KEY", "").strip()
APP_URL = os.environ.get("RENDER_EXTERNAL_URL", "").strip()

AUTO_TRADE = os.environ.get("AUTO_TRADE", "false").strip().lower() == "true"
TF = os.environ.get("TIMEFRAME", "5m").strip()
MIN_VOL = float(os.environ.get("MIN_VOL_M", "0.5"))
MIN_SCORE = int(os.environ.get("MIN_SCORE", "45"))
MIN_MULT = float(os.environ.get("MIN_MULT", "1.3"))
COOL_MIN = int(os.environ.get("COOLDOWN_MIN", "15"))

KASA_ORANI = 0.10
MAX_ISLEM = 4

P = "https://"
FAPI = P + "fapi." + "binance.com"
SAPI = P + "api." + "binance.com"
TRAPI = P + "www." + "binance.tr/open/v1"
TAPI = P + "api." + "telegram.org/bot" + BOT_TOKEN

sent, try_set, tr_step, positions = {}, set(), {}, {}
stat = {"durum": "Baslatiliyor", "auto_trade": AUTO_TRADE, "kur": 0, "acik_islem": 0}
last_upd_id = 0
lock = threading.Lock()

def req_json(u, body=None, headers=None, method=None, timeout=15):
    try:
        hdr = {"User-Agent": "Mozilla/5.0"}
        if headers:
            hdr.update(headers)
        data = body.encode("utf-8") if isinstance(body, str) else (json.dumps(body).encode("utf-8") if body else None)
        if body and not isinstance(body, str) and "Content-Type" not in hdr:
            hdr["Content-Type"] = "application/json"
        r = urllib.request.Request(u, data=data, headers=hdr, method=method)
        with urllib.request.urlopen(r, timeout=timeout) as res:
            return json.loads(res.read().decode())
    except Exception as e:
        print("Istek Hatasi:", e, flush=True)
        return None

def tr_signed(path, params=None, method="GET"):
    if not TR_KEY or not TR_SEC:
        return None
    p = dict(params or {})
    p["timestamp"] = int(time.time() * 1000)
    p["recvWindow"] = 5000
    qs = urllib.parse.urlencode(p)
    sig = hmac.new(TR_SEC.encode("utf-8"), qs.encode("utf-8"), hashlib.sha256).hexdigest()
    full_qs = f"{qs}&signature={sig}"
    hdr = {"X-MBX-APIKEY": TR_KEY, "Content-Type": "application/x-www-form-urlencoded"}
    if method == "GET":
        return req_json(f"{TRAPI}{path}?{full_qs}", headers=hdr, method="GET")
    return req_json(f"{TRAPI}{path}", body=full_qs, headers=hdr, method="POST")

def fmt(v):
    return f"{v:.2f}" if v >= 1000 else (f"{v:.4f}" if v >= 1 else f"{v:.6f}")

def round_step(qty, step):
    if step <= 0:
        return round(qty, 4)
    s = f"{step:.10f}".rstrip("0")
    dec = len(s.split(".")[1]) if "." in s else 0
    return round(int(qty / step) * step, dec)

def send_tg(txt, copy_txt=None):
    if not BOT_TOKEN or not CHAT_ID:
        print("HATA: BOT_TOKEN veya CHAT_ID bos!", flush=True)
        return False
    p = {"chat_id": CHAT_ID, "text": f"<code>{txt}</code>", "parse_mode": "HTML"}
    if copy_txt:
        p["reply_markup"] = {"inline_keyboard": [[{"text": "Kopyala", "copy_text": {"text": copy_txt}}]]}
    r = req_json(TAPI + "/sendMessage", p)
    return bool(r and r.get("ok"))

def load_markets():
    d = req_json(SAPI + "/api/v3/exchangeInfo")
    if d and "symbols" in d:
        for s in d["symbols"]:
            if s.get("quoteAsset") == "TRY" and s.get("status") == "TRADING":
                base = s["baseAsset"]
                try_set.add(base)
                for f in s.get("filters", []):
                    if f.get("filterType") == "LOT_SIZE":
                        tr_step[base] = float(f.get("stepSize", 0.0001))

def get_rate():
    d = req_json(SAPI + "/api/v3/ticker/price?symbol=USDTTRY")
    return float(d["price"]) if d and "price" in d else 0.0

def get_try_price(base):
    d = req_json(f"{SAPI}/api/v3/ticker/price?symbol={base}TRY")
    return float(d["price"]) if d and "price" in d else 0.0

def get_try_balance():
    res = tr_signed("/account/spot/asset", {"asset": "TRY"}, "GET")
    if res and res.get("code") == 0 and "data" in res:
        return float(res["data"].get("free", 0.0))
    return 0.0

def tr_buy_market(base, try_amount, price_try):
    qty = round_step(try_amount / price_try, tr_step.get(base, 0.0001))
    if qty <= 0:
        return {"code": -1, "msg": "Miktar cok dusuk"}, 0.0
    res = tr_signed("/orders", {"symbol": f"{base}_TRY", "side": 0, "type": 2, "quantity": f"{qty:g}"}, "POST")
    return res, qty

def tr_sell_market(base, qty):
    q = round_step(qty, tr_step.get(base, 0.0001))
    if q <= 0:
        return None
    return tr_signed("/orders", {"symbol": f"{base}_TRY", "side": 1, "type": 2, "quantity": f"{q:g}"}, "POST")

def close_all_positions():
    with lock:
        if not positions:
            return "Acik pozisyon bulunmuyor."
        closed = []
        for base in list(positions.keys()):
            pos = positions[base]
            if AUTO_TRADE:
                tr_sell_market(base, pos["qty"])
            closed.append(f"{base}TRY")
            del positions[base]
        stat["acik_islem"] = len(positions)
        return "Tum pozisyonlar kapatildi: " + ", ".join(closed)

def handle_tg_command(txt):
    global AUTO_TRADE, KASA_ORANI, MAX_ISLEM, MIN_SCORE, MIN_MULT
    print("Komut islendi:", txt, flush=True)
    parts = txt.strip().split()
    cmd = parts[0].lower().split("@")[0]

    if cmd == "/bakiye":
        bakiye = get_try_balance() if TR_KEY else 0.0
        send_tg(f"Kullanilabilir TRY Bakiye: {bakiye:.2f} TRY")
    elif cmd == "/durum":
        bakiye = get_try_balance() if TR_KEY else 0.0
        with lock:
            acik = ", ".join([f"{k}({fmt(v['entry'])})" for k, v in positions.items()]) or "Yok"
            cnt = len(positions)
        mod_str = "CANLI ISLEM" if AUTO_TRADE else "SIMULASYON"
        msg_str = f"DURUM RAPORU\nMod: {mod_str}\nUSDT/TRY: {stat['kur']}\nTRY Bakiye: {bakiye:.2f} TRY\nKasa Orani: %{int(KASA_ORANI * 100)} | Max Islem: {MAX_ISLEM}\nMin Skor: {MIN_SCORE} | Hacim Carpani: {MIN_MULT}\nAcik Islem ({cnt}/{MAX_ISLEM}): {acik}"
        send_tg(msg_str)
    elif cmd == "/canli":
        AUTO_TRADE = True
        stat["auto_trade"] = True
        send_tg("Otomatik Canli Islem Modu AKTIF edildi.")
    elif cmd == "/simulasyon":
        AUTO_TRADE = False
        stat["auto_trade"] = False
        send_tg("Simulasyon Moduna gecildi. Gercek emir gonderilmeyecek.")
    elif cmd == "/kapat":
        send_tg(close_all_positions())
    elif cmd == "/kasa":
        if len(parts) < 2:
            send_tg("Eksik deger. Ornek: /kasa 15")
            return
        try:
            val = float(parts[1])
            if 1 <= val <= 100:
                KASA_ORANI = val / 100.0
                send_tg(f"Islem basina kasa orani %{val:g} olarak guncellendi.")
            else:
                send_tg("Oran 1 ile 100 arasinda olmalidir. Ornek: /kasa 15")
        except Exception:
            send_tg("Gecersiz deger. Ornek: /kasa 15")
    elif cmd == "/max":
        if len(parts) < 2:
            send_tg("Eksik deger. Ornek: /max 5")
            return
        try:
            val = int(parts[1])
            if 1 <= val <= 20:
                MAX_ISLEM = val
                send_tg(f"Maksimum acik islem sayisi {MAX_ISLEM} olarak guncellendi.")
            else:
                send_tg("Islem sayisi 1 ile 20 arasinda olmalidir. Ornek: /max 5")
        except Exception:
            send_tg("Gecersiz deger. Ornek: /max 5")
    elif cmd == "/skor":
        if len(parts) < 2:
            send_tg("Eksik deger. Ornek: /skor 50")
            return
        try:
            val = int(parts[1])
            if 10 <= val <= 100:
                MIN_SCORE = val
                send_tg(f"Minimum sinyal skoru {MIN_SCORE} olarak guncellendi.")
            else:
                send_tg("Skor 10 ile 100 arasinda olmalidir. Ornek: /skor 50")
        except Exception:
            send_tg("Gecersiz deger. Ornek: /skor 50")
    elif cmd in ("/yardim", "/start"):
        help_str = "KOMUT LISTESI:\n/bakiye - TRY bakiye sorgula\n/durum - Bot, ayar ve pozisyon ozeti\n/canli - Gercek alim-satimi ac\n/simulasyon - Test moduna gec\n/kapat - Tum acik islemleri kapat\n/kasa 15 - Kasa oranini %15 yap\n/max 5 - Max acik islem sayisini 5 yap\n/skor 50 - Min sinyal skorunu 50 yap"
        send_tg(help_str)
    else:
        send_tg("Bilinmeyen komut. Liste icin /yardim yazin.")

def tg_loop():
    global last_upd_id
    if not BOT_TOKEN or not CHAT_ID:
        print("TG Dongusu baslatilamadi: Token veya Chat ID eksik.", flush=True)
        return
    req_json(f"{TAPI}/deleteWebhook?drop_pending_updates=false")
    print("TG Komut dinleyici aktif edildi.", flush=True)
    while True:
        try:
            u = f"{TAPI}/getUpdates?offset={last_upd_id + 1}&timeout=5"
            d = req_json(u, timeout=10)
            if d and d.get("ok"):
                for upd in d.get("result", []):
                    last_upd_id = max(last_upd_id, upd["update_id"])
                    msg = upd.get("message", {})
                    incoming_id = str(msg.get("chat", {}).get("id", "")).strip()
                    txt = msg.get("text", "").strip()
                    if txt:
                        print(f"Gelen mesaj ({incoming_id}): {txt}", flush=True)
                    if incoming_id == CHAT_ID and txt.startswith("/"):
                        threading.Thread(target=handle_tg_command, args=(txt,), daemon=True).start()
        except Exception as e:
            print("TG Dongu hatasi:", e, flush=True)
        time.sleep(0.5)

def keep_alive_loop():
    while True:
        time.sleep(480)
        if APP_URL:
            req_json(APP_URL, timeout=10)

def manage_positions():
    with lock:
        bases = list(positions.keys())
    for base in bases:
        with lock:
            if base not in positions:
< MAX_ISLEM)
if can_open:
if AUTO_TRADE:
free_try = get_try_balance()
order_try = max(free_try * KASA_ORANI, 11.0)
if free_try >= order_try:
res, qty = tr_buy_market(b, order_try, s["entry"])
if res and res.get("code") == 0:
with lock:
positions[b] = {"entry": s["entry"], "qty": qty, "tp1": s["tp1"], "tp2": s["tp2"], "sl": s["sl"], "tp1_hit": False}
send_tg(f"OTOMATIK ALIM YAPILDI: {b}TRY\nAdet: {qty:g} | Tutar: ~{order_try:.2f} TRY\nGiris: {fmt(s['entry'])}\nTP1 (%50): {fmt(s['tp1'])}\nTP2 (%50): {fmt(s['tp2'])}\nStop: {fmt(s['sl'])}")
else:
send_tg(f"ALIM HATASI ({b}TRY): {res}")
else:
send_tg(f"YETERSIZ BAKIYE ({b}TRY): {free_try:.2f} TRY")
else:
with lock:
positions[b] = {"entry": s["entry"], "qty": 1.0, "tp1": s["tp1"], "tp2": s["tp2"], "sl": s["sl"], "tp1_hit": False}
send_tg(f"[SIMULASYON] ALIM: {b}TRY\nGiris: {fmt(s['entry'])} | TP1: {fmt(s['tp1'])} | TP2: {fmt(s['tp2'])} | Stop: {fmt(s['sl'])}")
def loop():
load_markets()
bakiye = get_try_balance() if TR_KEY else 0.0
send_tg(f"Binance TR Bot Aktif.\nMod: {'CANLI ISLEM' if AUTO_TRADE else 'SIMULASYON'}\nTRY Bakiye: {bakiye:.2f} TRY\nKomutlar icin /yardim yazin.")
while True:
try:
scan()
except Exception as e:
print("Dongu hatasi:", e, flush=True)
time.sleep(20)
class H(BaseHTTPRequestHandler):
def do_GET(self):
self.send_response(200)
self.send_header("Content-type", "application/json")
self.end_headers()
self.wfile.write(json.dumps(stat).encode())
def log_message(self, *a):
pass
if name == "main":
threading.Thread(target=tg_loop, daemon=True).start()
threading.Thread(target=keep_alive_loop, daemon=True).start()
threading.Thread(target=loop, daemon=True).start()
HTTPServer(("0.0.0.0", int(os.environ.get("PORT", "10000"))), H).serve_forever()
