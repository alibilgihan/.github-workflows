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
MIN_SCORE = int(os.environ.get("MIN_SCORE", "60"))
MIN_MULT = float(os.environ.get("MIN_MULT", "1.3"))
COOL_MIN = int(os.environ.get("COOLDOWN_MIN", "15"))

KASA_ORANI = 0.15
MAX_ISLEM = 2

P = "https://"
FAPI = P + "fapi." + "binance.com"
SAPI = P + "api." + "binance.com"
TRAPI = P + "www." + "binance.tr/open/v1"
TAPI = P + "api." + "telegram.org/bot" + BOT_TOKEN

sent, try_set, tr_step, positions = {}, set(), {}, {}
stat = {"durum": "Baslatiliyor", "auto_trade": AUTO_TRADE, "kur": 0, "acik_islem": 0}
last_upd_id = 0
lock = threading.Lock()
ban_until = 0

def req_json(u, body=None, headers=None, method=None, timeout=15):
    global ban_until
    if ("binance.com" in u) and time.time() < ban_until:
        return None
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
    except urllib.error.HTTPError as e:
        if e.code in (418, 429):
            ban_until = time.time() + 180
            print(f"Binance Hiz Siniri ({e.code}): 3 dakika mola verildi.", flush=True)
        else:
            print(f"HTTP Hatasi ({e.code}):", u, flush=True)
        return None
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

def get_asset_balance(asset):
    res = tr_signed("/account/spot/asset", {"asset": asset}, "GET")
    if res and res.get("code") == 0 and "data" in res:
        return float(res["data"].get("free", 0.0))
    return 0.0

def get_try_balance():
    return get_asset_balance("TRY")

def sync_wallet_positions():
    if not TR_KEY or not try_set:
        return
    res = tr_signed("/account/spot", {}, "GET")
    if not res or res.get("code") != 0:
        return
    assets = res.get("data", {}).get("accountAssets", [])
    recovered = []
    for item in assets:
        asset = item.get("asset", "")
        free_qty = float(item.get("free", 0.0))
        if asset == "TRY" or asset not in try_set or free_qty <= 0:
            continue
        cur_price = get_try_price(asset)
        if cur_price <= 0:
            continue
        val_try = free_qty * cur_price
        if val_try >= 10.0:
            with lock:
                if asset not in positions:
                    positions[asset] = {
                        "entry": cur_price,
                        "qty": free_qty,
                        "tp1": cur_price * 1.015,
                        "tp2": cur_price * 1.03,
                        "sl": cur_price * 0.985,
                        "tp1_hit": False
                    }
                    recovered.append(f"{asset}TRY ({free_qty:g})")
    if recovered:
        send_tg("Cuzdandaki mevcut coinler takibe alindi:\n" + ", ".join(recovered))

def tr_buy_market(base, try_amount, price_try):
    qty = round_step(try_amount / price_try, tr_step.get(base, 0.0001))
    if qty <= 0:
        return {"code": -1, "msg": "Miktar cok dusuk"}, 0.0
    res = tr_signed("/orders", {"symbol": f"{base}_TRY", "side": 0, "type": 2, "quantity": f"{qty:g}"}, "POST")
    time.sleep(1.5)
    real_qty = get_asset_balance(base)
    return res, (real_qty if real_qty > 0 else qty)

def tr_sell_market(base, target_qty):
    real_free = get_asset_balance(base)
    if real_free <= 0:
        return {"code": -2, "msg": "Cuzdanda bakiye yok"}, 0.0
    sell_raw = min(target_qty, real_free)
    q = round_step(sell_raw, tr_step.get(base, 0.0001))
    if q <= 0:
        return {"code": -1, "msg": "Satis miktari adim altinda"}, 0.0
    res = tr_signed("/orders", {"symbol": f"{base}_TRY", "side": 1, "type": 2, "quantity": f"{q:g}"}, "POST")
    return res, q

def close_all_positions():
    with lock:
        bases = list(positions.keys())
    if not bases:
        return "Acik pozisyon bulunmuyor."
    closed = []
    for base in bases:
        with lock:
            pos = positions.get(base)
        if not pos:
            continue
        if AUTO_TRADE:
            real_q = get_asset_balance(base)
            if real_q > 0:
                tr_sell_market(base, real_q)
        closed.append(f"{base}TRY")
        with lock:
            positions.pop(base, None)
    stat["acik_islem"] = len(positions)
    return "Tum pozisyonlar kapatildi: " + ", ".join(closed)

def handle_tg_command(txt):
    global AUTO_TRADE, KASA_ORANI, MAX_ISLEM, MIN_SCORE, MIN_MULT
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
if AUTO_TRADE:
sync_wallet_positions()
bakiye = get_try_balance() if TR_KEY else 0.0
send_tg(f"Binance TR Bot Aktif.\nMod: {'CANLI ISLEM' if AUTO_TRADE else 'SIMULASYON'}\nTRY Bakiye: {bakiye:.2f} TRY\nKomutlar icin /yardim yazin.")
while True:
try:
scan()
except Exception as e:
print("Dongu hatasi:", e, flush=True)
time.sleep(30)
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
