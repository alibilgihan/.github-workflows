os, time, json, hmac, hashlib, threading, urllib.request, urllib.parse kütüphanelerini içe aktarın.
http.server'dan HTTPServer ve BaseHTTPRequestHandler'ı içe aktarın.

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
CHAT_ID = os.environ.get("CHAT_ID", "")
TR_KEY = os.environ.get("BINANCE_TR_API_KEY", "")
TR_SEC = os.environ.get("BINANCE_TR_SECRET_KEY", "")

AUTO_TRADE = os.environ.get("AUTO_TRADE", "false").lower() == "true"
TF = os.environ.get("TIMEFRAME", "5m")
MIN_VOL = float(os.environ.get("MIN_VOL_M", "0.5"))
MIN_SCORE = int(os.environ.get("MIN_SCORE", "45"))
MIN_MULT = float(os.environ.get("MIN_MULT", "1,3"))
COOL_MIN = int(os.environ.get("COOLDOWN_MIN", "15"))

KASA_ORANI, MAX_ISLEM = 0,10, 4
P = "https://"
FAPI = P + "fapi." + "binance.com"
SAPI = P + "api." + "binance.com"
TRAPI = P + "www." + "binance.tr/open/v1"
TAPI = P + "api." + "telegram.org/bot" + BOT_TOKEN

gönderildi, try_set, tr_step, pozisyonlar = {}, set(), {}, {}
stat = {"durum": "Baslatılıyor", "auto_trade": AUTO_TRADE, "kur": 0, "acik_islem": 0}
last_upd_id = 0

def req_json(u, body=None, headers=None, method=None):
    Deneyin:
        hdr = {"User-Agent": "Mozilla/5.0"}
        Başlıklar varsa:
            hdr.update(headers)
        data = body.encode("utf-8") if isinstance(body, str) else (json.dumps(body).encode("utf-8") if body else None)
        Eğer body, isinstance(body, str) değilse ve "Content-Type" hdr içinde yoksa:
            hdr["Content-Type"] = "application/json"
        r = urllib.request.Request(u, data=data, headers=hdr, method=method)
        urllib.request.urlopen(r, timeout=12) ile res olarak:
            return json.loads(res.read().decode())
    e istisnası hariç:
        print("Hata:", u, e)
        Hiçbir şey döndürmez

def tr_signed(path, params=None, method="GET"):
    TR_KEY veya TR_SEC değilse:
        Hiçbir şey döndürmez
    p = sözlük(parametreler veya {})
    p["timestamp"] = int(time.time() * 1000)
    p["recvWindow"] = 5000
    qs = urllib.parse.urlencode(p)
    sig = hmac.new(TR_SEC.encode("utf-8"), qs.encode("utf-8"), hashlib.sha256).hexdigest()
    full_qs = f"{qs}&signature={sig}"
    hdr = {"X-MBX-APIKEY": TR_KEY, "Content-Type": "application/x-www-form-urlencoded"}
    Eğer method "GET" ise, req_json(f"{TRAPI}{path}?{full_qs}", headers=hdr, method="GET") döndür; aksi takdirde req_json(f"{TRAPI}{path}", body=full_qs, headers=hdr, method="POST") döndür.

def fmt(v):
    v >= 1000 ise f"{v:.2f}" döndür, aksi halde v >= 1 ise f"{v:.4f}" döndür, aksi halde f"{v:.6f}")

def round_step(qty, step):
    Eğer adım <= 0 ise:
        return round(qty, 4)
    s = f"{step:.10f}".rstrip("0")
    dec = len(s.split("."")[1]) eğer s içinde "." varsa, aksi halde 0
    return round(int(qty / step) * step, dec)

def send_tg(txt, copy_txt=None):
    BOT_TOKEN veya CHAT_ID değilse:
        Yanlış döndür
    p = {"chat_id": CHAT_ID, "text": f"<code>{txt}</code>", "parse_mode": "HTML"}
    eğer copy_txt varsa:
        p["reply_markup"] = {"inline_keyboard": [[{"text": "Kopyala", "copy_text": {"text": copy_txt}}]]}
    r = req_json(TAPI + "/sendMessage", p)
    bool(r ve r.get("ok")) döndür

def load_markets():
    d = req_json(SAPI + "/api/v3/exchangeInfo")
    Eğer d ve d'deki "semboller" ise:
        for s in d["symbols"]:
            Eğer s.get("quoteAsset") == "TRY" ve s.get("status") == "TRADING" ise:
                b = s["baseAsset"]
                try_set.add(b)
                s.get("filters", []) içindeki her f için:
                    if f.get("filterType") == "LOT_SIZE":
                        tr_step[b] = float(f.get("stepSize", 0.0001))

def get_rate():
    d = req_json(SAPI + "/api/v3/ticker/price?symbol=USDTTRY")
    d ve "price" değerleri d içinde yer alıyorsa float(d["price"]) döndür, aksi halde 0.0 döndür.

def get_try_price(base):
    d = req_json(f"{SAPI}/api/v3/ticker/price?symbol={base}TRY")
    d ve "price" değerleri d içinde yer alıyorsa float(d["price"]) döndür, aksi halde 0.0 döndür.

def get_try_balance():
    res = tr_signed("/account/spot/asset", {"asset": "TRY"}, "GET")
    Eğer res ve res.get("code") == 0 ise ve res'te "data" varsa:
        return float(res["data"].get("free", 0.0))
    0,0 döndür

def tr_buy_market(base, try_amount, price_try):
    miktar = round_step(denenen_miktar / denenen_fiyat, tr_step.get(base, 0.0001))
    miktar <= 0 ise:
        return {"code": -1, "msg": "Miktar çok dusuk"}, 0.0
    res = tr_signed("/orders", {"symbol": f"{base}_TRY", "side": 0, "type": 2, "quantity": f"{qty:g}"}, "POST")
    res, qty döndür

def tr_sell_market(base, qty):
    q = round_step(qty, tr_step.get(base, 0.0001))
    Eğer q <= 0 ise:
        Hiçbir şey döndürmez
    return tr_signed("/orders", {"symbol": f"{base}_TRY", "side": 1, "type": 2, "quantity": f"{q:g}"}, "POST")

def close_all_positions():
    Konumlar değilse:
        return "Açık konumda bulunmuyor."
    kapalı = []
    for base in list(positions.keys()):
        pos = positions[base]
        eğer AUTO_TRADE:
            tr_sell_market(base, pos["qty"])
        closed.append(f"{base}TRY")
        del positions[base]
    return "Tüm pozisyonlar kapatıldı: " + ", ".join(closed)

def check_telegram_commands():
    global last_upd_id, AUTO_TRADE
    BOT_TOKEN veya CHAT_ID değilse:
        return
    u = f"{TAPI}/getUpdates?offset={last_upd_id + 1}&timeout=1"
    d = req_json(u)
    eğer d değilse veya d.get("ok") değilse:
        return
    for upd in d.get("result", []):
        son_güncelleme_kimliği = max(son_güncelleme_kimliği, güncelleme["güncelleme_kimliği"])
        mesaj = upd.get("mesaj", {})
        if str(msg.get("chat", {}).get("id", ""))) != str(CHAT_ID):
            devam et
        txt = msg.get("text", "").strip().lower()
        if txt == "/durum":
            bakiye = get_try_balance() eğer TR_KEY ise, aksi halde 0.0
            acik = ", ".join([f"{k}({fmt(v['entry'])})" for k, v in positions.items()]) or "Yok"
            send_tg(f"DURUM RAPORU
Mod: {'CANLI ISLEM' if AUTO_TRADE else 'SIMULASYON'}
USDT/TRY: {stat['kur']}
Bakiye'yi deneyin: {bakiye:.2f}
Açık İşlem ({len(positions)}/{MAX_ISLEM}): {acik}")
        elif txt == "/bakiye":
            bakiye = get_try_balance() eğer TR_KEY ise, aksi halde 0.0
            send_tg(f"Kullanılabilir TRY Bakiye: {bakiye:.2f} TRY")
        elif txt == "/canli":
            AUTO_TRADE = True
            stat["auto_trade"] = True
            send_tg("Otomatik İşlem Modu AKTİF edildi.")
        elif txt == "/simulasyon":
            AUTO_TRADE = False
            stat["auto_trade"] = False
            send_tg("Simulasyon Moduna geçildi. Gercek emir gonderilmeyecek.")
        elif txt == "/kapat":
            res_txt = close_all_positions()
            send_tg(res_txt)
        elif txt == "/yardim":
            send_tg("KOMUT LISTESI:
/durum - Bot ve konumu ozeti
/bakiye - TRY bakiye sorgula
/canli - Gercek alim-satimi ac
/simülasyon - Testler gec
/kapat - Tüm açık işlemleri kapat")

def manage_positions():
    for base in list(positions.keys()):
        pos = positions[base]
        cur = get_try_price(base)
        Eğer cur <= 0 ise:
            devam et
        if cur <= pos["sl"]:
            eğer AUTO_TRADE:
                tr_sell_market(base, pos["qty"])
            send_tg(f"ZARAR DURDUR: {base}DENEYİN"
Cikis: {fmt(cur)} | Giriş: {fmt(pos['giriş'])}")
            del positions[base]
            devam et
        eğer pos["tp1_hit"] değilse ve cur >= pos["tp1"] ise:
            sell_qty = round_step(pos["qty"] * 0.5, tr_step.get(base, 0.0001))
            Eğer sell_qty > 0 ise:
                eğer AUTO_TRADE:
                    tr_sell_market(base, sell_qty)
                pos["qty"] = round_step(pos["qty"] - sell_qty, tr_step.get(base, 0.0001))
                pos["sl"] = pos["entry"]
                pos["tp1_hit"] = True
                send_tg(f"TP1 ALINDI (%50 Satıldı): {base}TRY
Fiyat: {fmt(cur)}
Yeni Durak: {fmt(pos['sl'])}")
                devam et
        if cur >= pos["tp2"]:
            eğer AUTO_TRADE:
                tr_sell_market(base, pos["qty"])
            send_tg(f"TP2 TAMAMLANDI (%100 Kapandi): {base}TRY
Cikis: {fmt(cur)} | Giriş: {fmt(pos['giriş'])}")
            del positions[base]

def ema(c, p):
    k = 2.0 / (p + 1)
    e = toplam(c[:p]) / p
    for x in c[p:]:
        e = x * k + e * (1 - k)
    return e

def atr(kl):
    trs = [max(float(kl[i][2]) - float(kl[i][3]), abs(float(kl[i][2]) - float(kl[i-1][4])), abs(float(kl[i][3]) - float(kl[i-1][4]))) for i in range(1, len(kl))]
    14.0 değerini döndür

def scan():
    try_set değilse:
        load_markets()
    check_telegram_commands()
    manage_positions()
    oran = oranı al()
    Değilse puanla:
        return
    tks = req_json(FAPI + "/fapi/v1/ticker/24hr")
    Değilse teşekkürler:
        return
    ls = sorted([t for t in tks if t["symbol"].endswith("USDT") and float(t["quoteVolume"]) >= MIN_VOL * 1e6], key=lambda x: float(x["quoteVolume"]), reverse=True)[:300]
    sigs = []
    for c in ls:
        temel = c["sembol"].değiştir("USDT", "")
        Eğer try_set ve base try_set içinde değilse:
            devam et
        kl = req_json(f"{FAPI}/fapi/v1/klines?symbol={c['symbol']}&interval={TF}&limit=50")
        Eğer kl değilse veya len(kl) < 50 ise:
            devam et
        cl, vl = [float(k[4]) for k in kl], [float(k[5]) for k in kl]
        p = cl[-1]
        vm = vl[-1] / (sum(vl[-24:]) / 24.0 veya 1.0)
        anne = ((p - cl[-11]) / cl[-11]) * 100.0
        chg = ((p - float(kl[-1][1])) / float(kl[-1][1])) * 100.0
        sc = (30 eğer ema(cl, 20) > ema(cl, 50) ve p > ema(cl, 20) ise, aksi halde 0) + (25 eğer vm > 1.5 ise, aksi halde 0) + (25 eğer mom > 1.5 ise, aksi halde 0) + (20 eğer chg > 0.3 ise, aksi halde 0)
        Eğer sc >= MIN_SCORE ve vm >= MIN_MULT ise:
            a = atr(kl)
            et = p * oran
            sigs.append({"sc": sc, "base": base, "entry": et, "b1": fmt(et * 0.999), "b2": fmt(et * 1.001), "tp1": (p + a * 2.0) * rate, "tp2": (p + a * 3.5) * rate, "tp3": (p + a * 5.0) * rate, "sl": (p - a * 1.5) * rate})
        time.sleep(0.05)

    sigs.sort(key=lambda x: x["sc"], reverse=True)
    stat.update({"durum": "Aktif", "auto_trade": AUTO_TRADE, "kur": round(rate, 2), "acik_islem": len(positions)})

    şimdi = zaman.zaman()
    s için sigs'te:
        b = s["base"]
        Eğer b, gönderilenler arasındaysa ve şimdi - gönderilen[b] < COOL_MIN * 60 ise:
            devam et
        raw_msg = f"{b}TRY
{s['b1']} - {s['b2']} satın al
{fmt(s['tp1'])}, {fmt(s['tp2'])}, {fmt(s['tp3'])} sat
durdur {fmt(s['sl'])}"
        if send_tg(raw_msg, raw_msg):
            gönderilen[b] = şimdi
        Eğer b pozisyonlar arasında değilse ve pozisyonların uzunluğu MAX_ISLEM'den küçükse:
            eğer AUTO_TRADE:
                free_try = get_try_balance()
                sipariş_deneme = maksimum(ücretsiz_deneme * KASA_ORANI, 11.0)
                Eğer free_try >= order_try ise:
                    res, qty = tr_buy_market(b, order_try, s["entry"])
                    Eğer res ve res.get("code") == 0 ise:
                        pozisyonlar[b] = {"giriş": s["giriş"], "miktar": miktar, "tp1": s["tp1"], "tp2": s["tp2"], "sl": s["sl"], "tp1_isabet": Yanlış}
                        send_tg(f"OTOMATİK ALIM YAPILDI: {b}TRY
Adet: {qty:g} | Tutar: ~{order_try:.2f} TL
Giris: {fmt(s['entry'])}
TP1 (%50): {fmt(s['tp1'])}
TP2 (%50): {fmt(s['tp2'])}
Durdur: {fmt(s['sl'])}")
                    aksi takdirde:
                        send_tg(f"ALIM HATASI ({b}TRY: {res}")
                aksi takdirde:
                    send_tg(f"YETERSİZ BAKIYE ({b}TRY): {free_try:.2f} TRY")
            aksi takdirde:
                pozisyonlar[b] = {"giriş": s["giriş"], "miktar": 1.0, "tp1": s["tp1"], "tp2": s["tp2"], "sl": s["sl"], "tp1_isabet": Yanlış}
                send_tg(f"[SİMÜLASYON] ALIM: {b}TRY
Giris: {fmt(s['entry'])} | TP1: {fmt(s['tp1'])} | TP2: {fmt(s['tp2'])} | Stop: {fmt(s['sl'])}")

def loop():
    load_markets()
    bakiye = get_try_balance() eğer TR_KEY ise, aksi halde 0.0
    send_tg(f"Binance TR Bot Aktif.
Mod: {'CANLI ISLEM' if AUTO_TRADE else 'SIMULASYON'}
Bakiye'yi deneyin: {bakiye:.2f}
Komutlar için /yardım yazın.")
    while True:
        Deneyin:
            scan()
        e istisnası hariç:
            print("Dongu hatası:", e)
        time.sleep(20)

sınıf H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(stat).encode())
    def log_message(self, *a):
        geç

Eğer __name__ == "__main__" ise:
    threading.Thread(target=loop, daemon=True).start()
    HTTPServer(("0.0.0.0", int(os.environ.get("PORT", "10000"))), H).serve_forever()
