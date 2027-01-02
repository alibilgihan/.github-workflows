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

def req_json(u, body=None, headers=None, method=None):
    try:
        hdr = {"User-Agent": "Mozilla/5.0"}
        if headers:
            hdr.update(headers)
        data = body.encode("utf-8") if isinstance(body, str) else (json.dumps(body).encode("utf-8") if body else None)
        if body and not isinstance(body, str) and "Content-Type" not in hdr:
            hdr["Content-Type"] = "application/json"
        r = urllib.request.Request(u, data=data, headers=hdr, method=method)
        with urllib.request.urlopen(r, timeout=12) as res:
            return json.loads(res.read().decode())
    except Exception as e:
        print("Istek Hatasi:", u, e)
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
    parts = txt.strip().split()
    cmd = parts[0].lower()

    if cmd == "/bakiye":
        bakiye = get_try_balance() if TR_KEY else 0.0
        send_tg(f"Kullanilabilir TRY Bakiye: {bakiye:.2f} TRY")
    elif cmd == "/durum":
        bakiye = get_try_balance() if TR_KEY else 0.0
        with lock:
            acik = ", ".join([f"{k}({fmt(v['entry'])})" for k, v in positions.items()]) or "Yok"
            cnt = len(positions)
        send_tg(
            f"DURUM RAPORU
"
            f"Mod: {'CANLI ISLEM' if AUTO_TRADE else 'SIMULASYON'}
"
            f"USDT/TRY: {stat['kur']}
"
            f"TRY Bakiye: {bakiye:.2f} TRY
"
            f"Kasa Orani: %{int(KASA_ORANI * 100)} | Max Islem: {MAX_ISLEM}
"
            f"Min Skor: {MIN_SCORE} | Hacim Carpani: {MIN_MULT}
"
            f"Acik Islem ({cnt}/{MAX_ISLEM}): {acik}"
        )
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
    elif cmd == "/kasa" and len(parts) > 1:
        try:
            val = float(parts[1])
            if 1 <= val <= 100:
                KASA_ORANI = val / 100.0
                send_tg(f"Islem basina kasa orani %{val:g} olarak guncellendi.")
            else:
                send_tg("Oran 1 ile 100 arasinda olmalidir. Ornek: /kasa 15")
        except Exception:
            send_tg("Gecersiz deger. Ornek: /kasa 15")
    elif cmd == "/max" and len(parts) > 1:
        try:
            val = int(parts[1])
            if 1 <= val <= 20:
                MAX_ISLEM = val
                send_tg(f"Maksimum acik islem sayisi {MAX_ISLEM} olarak guncellendi.")
            else:
                send_tg("Islem sayisi 1 ile 20 arasinda olmalidir. Ornek: /max 5")
        except Exception:
            send_tg("Gecersiz deger. Ornek: /max 5")
    elif cmd == "/skor" and len(parts) > 1:
        try:
            val = int(parts[1])
            if 10 <= val <= 100:
                MIN_SCORE = val
                send_tg(f"Minimum sinyal skoru {MIN_SCORE} olarak guncellendi.")
            else:
                send_tg("Skor 10 ile 100 arasinda olmalidir. Ornek: /skor 50")
        except Exception:
            send_tg("Gecersiz deger. Ornek: /skor 50")
    elif cmd == "/yardim":
        send_tg(
            "KOMUT LISTESI:
"
            "/bakiye - TRY bakiye sorgula
"
            "/durum - Bot, ayar ve pozisyon ozeti
"
            "/canli - Gercek alim-satimi ac
"
            "/simulasyon - Test moduna gec
"
            "/kapat - Tum acik islemleri kapat
"
            "/kasa 15 - Kasa oranini %15 yap
"
            "/max 5 - Max acik islem sayisini 5 yap
"
            "/skor 50 - Min sinyal skorunu 50 yap"
        )

def tg_loop():
    global last_upd_id
    while True:
        try:
            if BOT_TOKEN and CHAT_ID:
                u = f"{TAPI}/getUpdates?offset={last_upd_id + 1}&timeout=10"
                d = req_json(u)
                if d and d.get("ok"):
                    for upd in d.get("result", []):
                        last_upd_id = max(last_upd_id, upd["update_id"])
                        msg = upd.get("message", {})
                        if str(msg.get("chat", {}).get("id", "")) == str(CHAT_ID):
                            txt = msg.get("text", "")
                            if txt.startswith("/"):
                                handle_tg_command(txt)
        except Exception as e:
            print("TG Dongu hatasi:", e)
        time.sleep(1)

def manage_positions():
    with lock:
        bases = list(positions.keys())
    for base in bases:
        with lock:
            if base not in positions:
                continue
            pos = dict(positions[base])
        cur = get_try_price(base)
        if cur <= 0:
            continue
        if cur <= pos["sl"]:
            if AUTO_TRADE:
                tr_sell_market(base, pos["qty"])
            send_tg(f"STOP LOSS: {base}TRY
Cikis: {fmt(cur)} | Giris: {fmt(pos['entry'])}")
            with lock:
                positions.pop(base, None)
            continue
        if not pos["tp1_hit"] and cur >= pos["tp1"]:
            sell_qty = round_step(pos["qty"] * 0.5, tr_step.get(base, 0.0001))
            if sell_qty > 0:
                if AUTO_TRADE:
                    tr_sell_market(base, sell_qty)
                with lock:
                    if base in positions:
                        positions[base]["qty"] = round_step(pos["qty"] - sell_qty, tr_step.get(base, 0.0001))
                        positions[base]["sl"] = pos["entry"]
                        positions[base]["tp1_hit"] = True
                send_tg(f"TP1 ALINDI (%50 Satildi): {base}TRY
Fiyat: {fmt(cur)}
Yeni Stop: {fmt(pos['entry'])}")
                continue
        if cur >= pos["tp2"]:
            if AUTO_TRADE:
                tr_sell_market(base, pos["qty"])
            send_tg(f"TP2 TAMAMLANDI (%100 Kapandi): {base}TRY
Cikis: {fmt(cur)} | Giris: {fmt(pos['entry'])}")
            with lock:
                positions.pop(base, None)

def ema(c, p):
    k = 2.0 / (p + 1)
    e = sum(c[:p]) / p
    for x in c[p:]:
        e = x * k + e * (1 - k)
    return e

def atr(kl):
    trs = [max(float(kl[i][2]) - float(kl[i][3]), abs(float(kl[i][2]) - float(kl[i-1][4])), abs(float(kl[i][3]) - float(kl[i-1][4]))) for i in range(1, len(kl))]
    return sum(trs[-14:]) / 14.0

def scan():
    if not try_set:
        load_markets()
    manage_positions()
    rate = get_rate()
    if not rate:
        return
    tks = req_json(FAPI + "/fapi/v1/ticker/24hr")
    if not tks:
        return
    ls = sorted([t for t in tks if t["symbol"].endswith("USDT") and float(t["quoteVolume"]) >= MIN_VOL * 1e6], key=lambda x: float(x["quoteVolume"]), reverse=True)[:300]
    sigs = []
    for c in ls:
        base = c["symbol"].replace("USDT", "")
        if try_set and base not in try_set:
            continue
        kl = req_json(f"{FAPI}/fapi/v1/klines?symbol={c['symbol']}&interval={TF}&limit=50")
        if not kl or len(kl) < 50:
            continue
        cl, vl = [float(k[4]) for k in kl], [float(k[5]) for k in kl]
        p = cl[-1]
        vm = vl[-1] / (sum(vl[-24:]) / 24.0 or 1.0)
        mom = ((p - cl[-11]) / cl[-11]) * 100.0
        chg = ((p - float(kl[-1][1])) / float(kl[-1][1])) * 100.0
        sc = (30 if ema(cl, 20) > ema(cl, 50) and p > ema(cl, 20) else 0) + (25 if vm > 1.5 else 0) + (25 if mom > 1.5 else 0) + (20 if chg > 0.3 else 0)
        if sc >= MIN_SCORE and vm >= MIN_MULT:
            a = atr(kl)
            et = p * rate
            sigs.append({"sc": sc, "base": base, "entry": et, "b1": fmt(et * 0.999), "b2": fmt(et * 1.001), "tp1": (p + a * 2.0) * rate, "tp2": (p + a * 3.5) * rate, "tp3": (p + a * 5.0) * rate, "sl": (p - a * 1.5) * rate})
        time.sleep(0.05)

    sigs.sort(key=lambda x: x["sc"], reverse=True)
    with lock:
        pos_count = len(positions)
    stat.update({"durum": "Aktif", "auto_trade": AUTO_TRADE, "kur": round(rate, 2), "acik_islem": pos_count})

    now = time.time()
    for s in sigs:
        b = s["base"]
        if b in sent and now - sent[b] < COOL_MIN * 60:
            continue
        raw_msg = f"{b}TRY
buy {s['b1']} - {s['b2']}
sell {fmt(s['tp1'])}, {fmt(s['tp2'])}, {fmt(s['tp3'])}
stop {fmt(s['sl'])}"
        if send_tg(raw_msg, raw_msg):
            sent[b] = now
        with lock:
            can_open = (b not in positions and len(positions) < MAX_ISLEM)
        if can_open:
            if AUTO_TRADE:
                free_try = get_try_balance()
                order_try = max(free_try * KASA_ORANI, 11.0)
                if free_try >= order_try:
                    res, qty = tr_buy_market(b, order_try, s["entry"])
                    if res and res.get("code") == 0:
                        with lock:
                            positions[b] = {"entry": s["entry"], "qty": qty, "tp1": s["tp1"], "tp2": s["tp2"], "sl": s["sl"], "tp1_hit": False}
                        send_tg(f"OTOMATIK ALIM YAPILDI: {b}TRY
Adet: {qty:g} | Tutar: ~{order_try:.2f} TRY
Giris: {fmt(s['entry'])}
TP1 (%50): {fmt(s['tp1'])}
TP2 (%50): {fmt(s['tp2'])}
Stop: {fmt(s['sl'])}")
                    else:
                        send_tg(f"ALIM HATASI ({b}TRY): {res}")
                else:
                    send_tg(f"YETERSIZ BAKIYE ({b}TRY): {free_try:.2f} TRY")
            else:
                with lock:
                    positions[b] = {"entry": s["entry"], "qty": 1.0, "tp1": s["tp1"], "tp2": s["tp2"], "sl": s["sl"], "tp1_hit": False}
                send_tg(f"[SIMULASYON] ALIM: {b}TRY
Giris: {fmt(s['entry'])} | TP1: {fmt(s['tp1'])} | TP2: {fmt(s['tp2'])} | Stop: {fmt(s['sl'])}")

def loop():
    load_markets()
    bakiye = get_try_balance() if TR_KEY else 0.0
    send_tg(f"Binance TR Bot Aktif.
Mod: {'CANLI ISLEM' if AUTO_TRADE else 'SIMULASYON'}
TRY Bakiye: {bakiye:.2f} TRY
Komutlar icin /yardim yazin.")
    while True:
        try:
            scan()
        except Exception as e:
            print("Dongu hatasi:", e)
        time.sleep(20)

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(stat).encode())
    def log_message(self, *a):
        pass

if __name__ == "__main__":
    threading.Thread(target=tg_loop, daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
    HTTPServer(("0.0.0.0", int(os.environ.get("PORT", "10000"))), H).serve_forever()
