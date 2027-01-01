import os, time, json, threading, urllib.request
from http.server import HTTPServer, BaseHTTPRequestHandler

BOT_TOKEN = os.environ.get("BOT_TOKEN", "BURAYA_BOT_TOKEN_YAZIN")
CHAT_ID = os.environ.get("CHAT_ID", "BURAYA_CHAT_ID_YAZIN")

TF = os.environ.get("TIMEFRAME", "5m")
MIN_VOL = float(os.environ.get("MIN_VOL_M", "0.5"))
MIN_SCORE = int(os.environ.get("MIN_SCORE", "45"))
MIN_MULT = float(os.environ.get("MIN_MULT", "1.3"))
COOL_MIN = int(os.environ.get("COOLDOWN_MIN", "15"))

P = "https://"
FAPI = P + "fapi." + "binance.com"
SAPI = P + "api." + "binance.com"
TAPI = P + "api." + "telegram.org/bot" + BOT_TOKEN

sent = {}
try_set = set()
stat = {"durum": "Baslatiliyor", "kur": 0, "sinyal": 0}

def req_json(u, body=None):
    try:
        if body:
            r = urllib.request.Request(u, json.dumps(body).encode(), {"Content-Type": "application/json"})
        else:
            r = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(r, timeout=10) as res:
            return json.loads(res.read().decode())
    except Exception as e:
        print("Hata:", e)
        return None

def fmt(v):
    return f"{v:.2f}" if v >= 1000 else (f"{v:.4f}" if v >= 1 else f"{v:.6f}")

def send_tg(txt):
    if "BURAYA_" in BOT_TOKEN:
        print("Token eksik!")
        return False
    p = {
        "chat_id": CHAT_ID,
        "text": f"<code>{txt}</code>",
        "parse_mode": "HTML",
        "reply_markup": {"inline_keyboard": [[{"text": "Kopyala", "copy_text": {"text": txt}}]]}
    }
    r = req_json(TAPI + "/sendMessage", p)
    return bool(r and r.get("ok"))

def load_try():
    d = req_json(SAPI + "/api/v3/exchangeInfo")
    if d and "symbols" in d:
        try_set.update(s["baseAsset"] for s in d["symbols"] if s.get("quoteAsset") == "TRY" and s.get("status") == "TRADING")
        print("Aktif TRY:", len(try_set))

def get_rate():
    d = req_json(SAPI + "/api/v3/ticker/price?symbol=USDTTRY")
    return float(d["price"]) if d and "price" in d else 0.0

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
        load_try()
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
        cl = [float(k[4]) for k in kl]
        vl = [float(k[5]) for k in kl]
        p = cl[-1]
        vm = vl[-1] / (sum(vl[-24:]) / 24.0 or 1.0)
        mom = ((p - cl[-11]) / cl[-11]) * 100.0
        chg = ((p - float(kl[-1][1])) / float(kl[-1][1])) * 100.0
        sc = (30 if ema(cl, 20) > ema(cl, 50) and p > ema(cl, 20) else 0) + (25 if vm > 1.5 else 0) + (25 if mom > 1.5 else 0) + (20 if chg > 0.3 else 0)
        if sc >= MIN_SCORE and vm >= MIN_MULT:
            a = atr(kl)
            et = p * rate
            sigs.append((sc, base, fmt(et*0.999), fmt(et*1.001), fmt((p+a*2)*rate), fmt((p+a*3.5)*rate), fmt((p+a*5)*rate), fmt((p-a*1.5)*rate)))
        time.sleep(0.05)
    sigs.sort(reverse=True)
    stat.update({"durum": "Aktif", "kur": round(rate, 2), "sinyal": len(sigs)})
    print(f"[{time.strftime('%H:%M:%S')}] Kur: {rate:.2f} | Sinyal: {len(sigs)}")
    now = time.time()
    for sc, b, b1, b2, t1, t2, t3, sl in sigs:
        if b in sent and now - sent[b] < COOL_MIN * 60:
            continue
        if send_tg(f"{b}TRY\nbuy {b1} - {b2}\nsell {t1}, {t2}, {t3}\nstop {sl}"):
            sent[b] = now

def loop():
    load_try()
    send_tg("Test Modu Aktif (Skor: 30, Hacim: 1.0x).")
    while True:
        scan()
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
    threading.Thread(target=loop, daemon=True).start()
    HTTPServer(("0.0.0.0", int(os.environ.get("PORT", "10000"))), H).serve_forever()
