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
MIN_SCORE = int(os.environ.get("MIN_SCORE", "55"))
MIN_MULT = float(os.environ.get("MIN_MULT", "1.1"))
COOL_MIN = int(os.environ.get("COOLDOWN_MIN", "15"))

KASA_ORANI, MAX_ISLEM = 0.50, 1
SL_PCT, TP1_PCT, TP2_PCT, BE_PCT = 1.5, 1.5, 3.0, 0.3
P = "https://"
SAPI = P + "api." + "binance.com"
TRAPI = P + "www." + "binance.tr/open/v1"
TAPI = P + "api." + "telegram.org/bot" + BOT_TOKEN

sent, try_set, tr_step, tr_tick, positions = {}, set(), {}, {}, {}
stat = {"durum": "Aktif", "auto_trade": AUTO_TRADE, "kur": 0, "acik_islem": 0}
last_upd_id, ban_until = 0, 0
lock = threading.Lock()

def req_json(u, body=None, headers=None, method=None, timeout=15):
    global ban_until
    if "binance.com" in u and time.time() < ban_until: return None
    try:
        hdr = {"User-Agent": "Mozilla/5.0"}
        if headers: hdr.update(headers)
        data = body.encode() if isinstance(body, str) else (json.dumps(body).encode() if body else None)
        if body and not isinstance(body, str): hdr.setdefault("Content-Type", "application/json")
        with urllib.request.urlopen(urllib.request.Request(u, data=data, headers=hdr, method=method), timeout=timeout) as res:
            return json.loads(res.read().decode())
    except urllib.error.HTTPError as e:
        print(f"HTTP {e.code}: {u}", flush=True)
        if e.code in (418, 429): ban_until = time.time() + 180
        return None
    except Exception as e:
        print("Istek hatasi:", e, flush=True)
        return None

def tr_signed(path, params=None, method="GET"):
    if not TR_KEY or not TR_SEC: return None
    qs = urllib.parse.urlencode(dict(params or {}, timestamp=int(time.time() * 1000), recvWindow=5000))
    sig = hmac.new(TR_SEC.encode(), qs.encode(), hashlib.sha256).hexdigest()
    hdr = {"X-MBX-APIKEY": TR_KEY, "Content-Type": "application/x-www-form-urlencoded"}
    return req_json(f"{TRAPI}{path}?{qs}&signature={sig}", headers=hdr, method="GET") if method == "GET" else req_json(f"{TRAPI}{path}", body=f"{qs}&signature={sig}", headers=hdr, method="POST")

def fmt(v):
    return f"{v:.2f}" if v >= 1000 else (f"{v:.4f}" if v >= 1 else f"{v:.6f}")

def rstep(val, step):
    if step <= 0: return round(val, 4)
    st = f"{step:.10f}".rstrip("0")
    return round(int(val / step) * step, len(st.split(".")[1]) if "." in st else 0)

def send_tg(txt, cpy=None):
    if not BOT_TOKEN or not CHAT_ID: return False
    p = {"chat_id": CHAT_ID, "text": f"<code>{txt}</code>", "parse_mode": "HTML"}
    if cpy: p["reply_markup"] = {"inline_keyboard": [[{"text": "Kopyala", "copy_text": {"text": cpy}}]]}
    r = req_json(TAPI + "/sendMessage", p)
    return bool(r and r.get("ok"))

def load_markets():
    d = req_json(SAPI + "/api/v3/exchangeInfo")
    for s in (d or {}).get("symbols", []):
        if s.get("quoteAsset") == "TRY" and s.get("status") == "TRADING":
            b = s["baseAsset"]
            try_set.add(b)
            for f in s.get("filters", []):
                if f.get("filterType") == "LOT_SIZE": tr_step[b] = float(f.get("stepSize", 0.0001))
                elif f.get("filterType") == "PRICE_FILTER": tr_tick[b] = float(f.get("tickSize", 0.0001))

def get_pr(sym):
    d = req_json(f"{SAPI}/api/v3/ticker/price?symbol={sym}")
    return float(d["price"]) if d and "price" in d else 0.0

def get_bal(a):
    r = tr_signed("/account/spot/asset", {"asset": a}, "GET")
    return float(r["data"].get("free", 0.0)) if r and r.get("code") == 0 and "data" in r else 0.0

def tr_cancel_orders(b, oids=None):
    for oid in (oids or []):
        if oid:
            tr_signed("/orders/cancel", {"orderId": oid}, "POST")
            time.sleep(0.3)
    r = tr_signed("/orders", {"symbol": f"{b}_TRY"}, "GET")
    for o in (r or {}).get("data", {}).get("list", []):
        if str(o.get("status")) in ("0", "1", "NEW", "PARTIALLY_FILLED") and o.get("orderId"):
            tr_signed("/orders/cancel", {"orderId": o["orderId"]}, "POST")
            time.sleep(0.3)

def tr_limit_sell(b, qty, pr):
    q = rstep(qty, tr_step.get(b, 0.0001))
    p = rstep(pr, tr_tick.get(b, 0.0001))
    if q <= 0 or p <= 0 or q * p < 10.5: return None, 0.0
    res = tr_signed("/orders", {"symbol": f"{b}_TRY", "side": 1, "type": 1, "quantity": f"{q:g}", "price": f"{p:g}"}, "POST")
    oid = res.get("data", {}).get("orderId") if res and res.get("code") == 0 else None
    return oid, q

def place_smart_tps(b, rq, entry_pr, tp1_pr, tp2_pr, sl_pr):
    q_half = rstep(rq * 0.5, tr_step.get(b, 0.0001))
    q_rem = rstep(rq - q_half, tr_step.get(b, 0.0001))
    if q_half * tp1_pr >= 10.5 and q_rem * tp2_pr >= 10.5:
        tp1_id, _ = tr_limit_sell(b, q_half, tp1_pr)
        rem_free = get_bal(b) if tp1_id else rq
        tp2_id, _ = tr_limit_sell(b, rem_free, tp2_pr if tp1_id else tp1_pr)
    else:
        tp1_id, _ = tr_limit_sell(b, rq, tp1_pr)
        tp2_id = None
    return {"entry": entry_pr, "qty": rq, "tp1": tp1_pr, "tp2": tp2_pr, "sl": sl_pr, "tp1_id": tp1_id, "tp2_id": tp2_id, "tp1_hit": False}

def tr_buy_and_place_tps(b, amt, entry_pr, tp1_pr, tp2_pr, sl_pr):
    q = rstep(amt / entry_pr, tr_step.get(b, 0.0001))
    if q <= 0: return {"code": -1, "msg": "Miktar dusuk"}, None
    res = tr_signed("/orders", {"symbol": f"{b}_TRY", "side": 0, "type": 2, "quantity": f"{q:g}"}, "POST")
    if not res or res.get("code") != 0: return res, None
    time.sleep(1.5)
    rq = get_bal(b) or q
    return res, place_smart_tps(b, rq, entry_pr, tp1_pr, tp2_pr, sl_pr)

def tr_market_sell_all(b, oids=None):
    tr_cancel_orders(b, oids)
    time.sleep(2.5)
    total_sold = 0.0
    last_res = None
    for _ in range(2):
        rf = get_bal(b)
        q = rstep(rf, tr_step.get(b, 0.0001))
        pr = get_pr(b + "TRY")
        if q <= 0 or (pr > 0 and q * pr < 10.2):
            break
        res = tr_signed("/orders", {"symbol": f"{b}_TRY", "side": 1, "type": 2, "quantity": f"{q:g}"}, "POST")
        if res and res.get("code") == 0:
            total_sold += q
            last_res = res
        time.sleep(1.5)
    return (last_res or {"code": 0}), total_sold
def sync_wallet():
    r = tr_signed("/account/spot", {}, "GET")
    rec = []
    for it in (r or {}).get("data", {}).get("accountAssets", []):
        a, q = it.get("asset", ""), float(it.get("free", 0.0))
        if a != "TRY" and a in try_set and q > 0:
            pr = get_pr(a + "TRY")
            if pr > 0 and q * pr >= 10.5 and a not in positions:
                pos_d = place_smart_tps(a, q, pr, pr * (1.0 + TP1_PCT / 100.0), pr * (1.0 + TP2_PCT / 100.0), pr * (1.0 - SL_PCT / 100.0))
                with lock: positions[a] = pos_d
                rec.append(f"{a}TRY ({q:g})")
    if rec: send_tg("Cuzdandaki coinler borsaya TP emriyle baglandi:\n" + ", ".join(rec))

def handle_cmd(txt):
    global AUTO_TRADE, KASA_ORANI, MAX_ISLEM, MIN_SCORE, MIN_MULT, SL_PCT, TP1_PCT, TP2_PCT, BE_PCT
    pts = txt.strip().split()
    cmd = pts[0].lower().split("@")[0]
    if cmd == "/bakiye":
        send_tg(f"Kullanilabilir TRY Bakiye: {get_bal('TRY'):.2f} TRY")
    elif cmd == "/durum":
        with lock:
            acik = ", ".join([f"{k}({fmt(v['entry'])})" for k, v in positions.items()]) or "Yok"
            cnt = len(positions)
        send_tg(f"DURUM RAPORU\nMod: {'CANLI' if AUTO_TRADE else 'SIM'}\nUSDT/TRY: {stat['kur']}\nTRY Bakiye: {get_bal('TRY'):.2f} TRY\nKasa: %{int(KASA_ORANI*100)} | Max: {MAX_ISLEM}\nMin Skor: {MIN_SCORE} | Hacim: {MIN_MULT}\nR:R Ayari: SL -%{SL_PCT:g} | TP1 +%{TP1_PCT:g} | TP2 +%{TP2_PCT:g} | BE +%{BE_PCT:g}\nAcik ({cnt}/{MAX_ISLEM}): {acik}")
    elif cmd == "/canli":
        AUTO_TRADE = True
        send_tg("Canli Islem AKTIF.")
    elif cmd == "/simulasyon":
        AUTO_TRADE = False
        send_tg("Simulasyon Moduna gecildi.")
    elif cmd == "/kapat":
        with lock: items = list(positions.items())
        for b, pos in items:
            if AUTO_TRADE: tr_market_sell_all(b, [pos.get("tp1_id"), pos.get("tp2_id")])
            with lock: positions.pop(b, None)
        send_tg("Borsadaki emirler iptal edildi ve pozisyonlar kapatildi: " + (", ".join([k for k, _ in items]) or "Yok"))
    elif cmd == "/rr" and len(pts) >= 4:
        try:
            nsl, ntp1, ntp2 = float(pts[1]), float(pts[2]), float(pts[3])
            if 0.3 <= nsl <= 15.0 and 0.5 <= ntp1 <= 30.0 and ntp1 < ntp2 <= 50.0:
                SL_PCT, TP1_PCT, TP2_PCT = nsl, ntp1, ntp2
                send_tg(f"R:R Oranlari Guncellendi:\nSL: -%{SL_PCT:g} | TP1: +%{TP1_PCT:g} | TP2: +%{TP2_PCT:g}")
            else:
                send_tg("Gecersiz aralik. Ornek: /rr 1.5 1.5 3.0")
        except Exception:
            send_tg("Gecersiz format. Ornek: /rr 1.5 1.5 3.0")
    elif cmd == "/be" and len(pts) > 1:
        try:
            nbe = float(pts[1])
            if 0.0 <= nbe <= 5.0:
                BE_PCT = nbe
                send_tg(f"TP1 sonrasi karli stop seviyesi +%{BE_PCT:g} yapildi.")
            else:
                send_tg("Gecersiz deger (0 - 5 arasi olmali).")
        except Exception:
            send_tg("Gecersiz deger. Ornek: /be 0.3")
    elif cmd in ("/kasa", "/max", "/skor", "/hacim") and len(pts) > 1:
        try:
            v = float(pts[1])
            if cmd == "/kasa" and 1 <= v <= 100: KASA_ORANI = v / 100.0; send_tg(f"Kasa orani %{v:g} yapildi.")
            elif cmd == "/max" and 1 <= int(v) <= 20: MAX_ISLEM = int(v); send_tg(f"Max islem {MAX_ISLEM} yapildi.")
            elif cmd == "/skor" and 10 <= int(v) <= 100: MIN_SCORE = int(v); send_tg(f"Min skor {MIN_SCORE} yapildi.")
            elif cmd == "/hacim" and 0.1 <= v <= 10: MIN_MULT = v; send_tg(f"Min hacim carpani {MIN_MULT} yapildi.")
        except Exception: send_tg("Gecersiz deger.")
    elif cmd in ("/yardim", "/start"):
        send_tg("KOMUTLAR:\n/bakiye\n/durum\n/canli\n/simulasyon\n/kapat\n/kasa 50\n/max 1\n/skor 55\n/hacim 1.1\n/rr 1.5 1.5 3.0\n/be 0.3")

def tg_loop():
    global last_upd_id
    req_json(f"{TAPI}/deleteWebhook?drop_pending_updates=false")
    while True:
        d = req_json(f"{TAPI}/getUpdates?offset={last_upd_id + 1}&timeout=5", timeout=10)
        for u in (d or {}).get("result", []):
            last_upd_id = max(last_upd_id, u["update_id"])
            m = u.get("message", {})
            if str(m.get("chat", {}).get("id", "")).strip() == CHAT_ID and m.get("text", "").strip().startswith("/"):
                threading.Thread(target=handle_cmd, args=(m["text"].strip(),), daemon=True).start()
        time.sleep(0.5)

def keep_alive():
    while True:
        time.sleep(480)
        if APP_URL: req_json(APP_URL, timeout=10)

def manage_pos():
    with lock: bs = list(positions.keys())
    for b in bs:
        with lock: pos = dict(positions[b]) if b in positions else None
        cur = get_pr(b + "TRY") if pos else 0
        if not pos or cur <= 0: continue
        if cur <= pos["sl"]:
            res, sq = tr_market_sell_all(b, [pos.get("tp1_id"), pos.get("tp2_id")])
            if sq > 0 or (res and res.get("code") == 0):
                send_tg(f"STOP TETIKLENDI (Limitler Iptal + Satis): {b}TRY\nToplam Satilan: {sq:g} | Cikis: {fmt(cur)}")
                with lock: positions.pop(b, None)
        elif not pos["tp1_hit"] and cur >= pos["tp1"]:
            new_sl = pos["entry"] * (1.0 + BE_PCT / 100.0)
            with lock:
                if b in positions: positions[b].update({"sl": new_sl, "tp1_hit": True})
            if pos.get("tp2_id"):
                send_tg(f"TP1 SEVIYESI GORULDU: {b}TRY\nFiyat: {fmt(cur)}\nKalan TP2 icin Stop karli seviyeye (+%{BE_PCT:g} / {fmt(new_sl)}) cekildi.")
            else:
                send_tg(f"TP1 HEDEFI TAMAMLANDI: {b}TRY\nFiyat: {fmt(cur)}")
                with lock: positions.pop(b, None)
        elif cur >= pos["tp2"]:
            send_tg(f"TP2 HEDEFI TAMAMLANDI: {b}TRY\nFiyat: {fmt(cur)}")
            with lock: positions.pop(b, None)

def ema(c, p):
    k, e = 2.0 / (p + 1), sum(c[:p]) / p
    for x in c[p:]: e = x * k + e * (1 - k)
    return e

def atr(kl):
    trs = [max(float(kl[i][2]) - float(kl[i][3]), abs(float(kl[i][2]) - float(kl[i-1][4])), abs(float(kl[i][3]) - float(kl[i-1][4]))) for i in range(1, len(kl))]
    return sum(trs[-14:]) / 14.0
def scan():
    if time.time() < ban_until: return
    if not try_set: load_markets()
    manage_pos()
    rate = get_pr("USDTTRY")
    tks = req_json(SAPI + "/api/v3/ticker/24hr")
    if not rate or not tks: return
    aday = sorted([t for t in tks if t.get("symbol", "").endswith("USDT") and t["symbol"][:-4] in try_set and float(t.get("quoteVolume", 0)) >= MIN_VOL * 1e6], key=lambda x: float(x.get("priceChangePercent", 0)), reverse=True)[:40]
    sigs = []
    for c in aday:
        if time.time() < ban_until: break
        b = c["symbol"][:-4]
        kl = req_json(f"{SAPI}/api/v3/klines?symbol={c['symbol']}&interval={TF}&limit=50")
        if not kl or len(kl) < 50: time.sleep(0.2); continue
        cl, vl = [float(k[4]) for k in kl], [float(k[5]) for k in kl]
        p = cl[-1]
        avg_v = sum(vl[-26:-2]) / 24.0 or 1.0
        vm = max(vl[-2], vl[-1]) / avg_v
        mom = ((p - cl[-11]) / cl[-11]) * 100.0
        chg = ((cl[-2] - float(kl[-2][1])) / float(kl[-2][1])) * 100.0
        sc = (30 if ema(cl, 20) > ema(cl, 50) and p > ema(cl, 20) else 0) + (25 if vm > 1.15 else 0) + (25 if mom > 0.6 else 0) + (20 if chg > 0.15 else 0)
        if sc >= MIN_SCORE and vm >= MIN_MULT:
            a, et = atr(kl), p * rate
            tp1_val = max((p + a * 2.2) * rate, et * (1.0 + TP1_PCT / 100.0))
            tp2_val = max((p + a * 4.0) * rate, et * (1.0 + TP2_PCT / 100.0))
            tp3_val = max((p + a * 5.5) * rate, et * (1.0 + (TP2_PCT * 1.5) / 100.0))
            sl_val = max((p - a * 1.2) * rate, et * (1.0 - SL_PCT / 100.0))
            sigs.append({"sc": sc, "base": b, "entry": et, "b1": fmt(et * 0.999), "b2": fmt(et * 1.001), "tp1": tp1_val, "tp2": tp2_val, "tp3": tp3_val, "sl": sl_val})
        time.sleep(0.2)
    sigs.sort(key=lambda x: x["sc"], reverse=True)
    with lock: stat.update({"durum": "Aktif", "auto_trade": AUTO_TRADE, "kur": round(rate, 2), "acik_islem": len(positions)})
    now = time.time()
    for s in sigs:
        b = s["base"]
        if b in sent and now - sent[b] < COOL_MIN * 60: continue
        raw = f"{b}TRY\nbuy {s['b1']} - {s['b2']}\nsell {fmt(s['tp1'])}, {fmt(s['tp2'])}, {fmt(s['tp3'])}\nstop {fmt(s['sl'])}"
        if send_tg(raw, raw): sent[b] = now
        with lock: can_open = (b not in positions and len(positions) < MAX_ISLEM)
        if not can_open and AUTO_TRADE:
            print(f"[KACIRILAN SINYAL] {b}TRY | Skor: {s['sc']} | Fiyat: {fmt(s['entry'])} (Kota dolu)", flush=True)
            continue
        if can_open and AUTO_TRADE:
            ft = get_bal("TRY")
            ot = max(ft * KASA_ORANI, 22.0)
            if ft >= ot:
                res, pos_d = tr_buy_and_place_tps(b, ot, s["entry"], s["tp1"], s["tp2"], s["sl"])
                if res and res.get("code") == 0 and pos_d:
                    with lock: positions[b] = pos_d
                    tp_bilgi = "TP1 + TP2 Borsaya Islendi" if pos_d["tp2_id"] else "Tek Parca TP1 Borsaya Islendi"
                    send_tg(f"OTOMATIK ALIM + EMIRLER GIRILDI: {b}TRY\nNet Adet: {pos_d['qty']:g} | Tutar: ~{ot:.2f} TRY\nDurum: {tp_bilgi}\nGiris: {fmt(s['entry'])}\nTP1: {fmt(s['tp1'])} | TP2: {fmt(s['tp2'])} | SL: {fmt(s['sl'])}")

def loop():
    load_markets()
    if AUTO_TRADE: sync_wallet()
    send_tg(f"Binance TR Bot Aktif.\nMod: {'CANLI' if AUTO_TRADE else 'SIM'}\nTRY Bakiye: {get_bal('TRY'):.2f} TRY")
    while True:
        try: scan()
        except Exception as e: print("Hata:", e, flush=True)
        time.sleep(15)

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.send_header("Content-type", "application/json"); self.end_headers()
        self.wfile.write(json.dumps(stat).encode())
    def log_message(self, *a): pass

if __name__ == "__main__":
    threading.Thread(target=tg_loop, daemon=True).start()
    threading.Thread(target=keep_alive, daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
    HTTPServer(("0.0.0.0", int(os.environ.get("PORT", "10000"))), H).serve_forever()
